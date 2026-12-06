"""The ontology pin bump of a component (barte-ai-services/.github#89, plan #91): the script and the reusable workflow.

Offline: the registry and the forge are fakes injected into the script, and the repositories are temporary git
repositories whose `origin` is a local bare one.

    python3 -m unittest discover -s .github/scripts -p ontology_pin_bump_test.py -v
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import ontology_conformance as oc  # noqa: E402  (after the path insert)
import ontology_pin_bump as pb  # noqa: E402

OLD_DIGEST = "a" * 64
NEW_DIGEST = "b" * 64
OLD_IMAGE = f"ghcr.io/barte-ai-services/platform-ontology:0.4.0@sha256:{OLD_DIGEST}"
NEW_IMAGE = f"ghcr.io/barte-ai-services/platform-ontology:0.5.0@sha256:{NEW_DIGEST}"
VERSION_YML = f"image: {OLD_IMAGE}\nmax_lag: 1\n"
OLD_INDEX = '{"version": "0.4.0"}\n'
WORKFLOW_PATH = REPO / ".github" / "workflows" / "ontology-pin-bump.yml"
WORKFLOW = WORKFLOW_PATH.read_text(encoding="utf-8") if WORKFLOW_PATH.exists() else ""
SCRIPTS_TEST = (REPO / ".github" / "workflows" / "scripts-test.yml").read_text(encoding="utf-8")
DOC_PATH = REPO / "docs" / "ontology-pin-bump.md"
DOC = DOC_PATH.read_text(encoding="utf-8") if DOC_PATH.exists() else ""
APP_TOKEN = "app-token-secret"


class FakeResponse:
    def __init__(self, body: Any = b"", headers: dict[str, str] | None = None) -> None:
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.headers = headers or {}

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class FakeRegistry:
    """ghcr.io: the token exchange, the tags list and the manifest HEAD."""

    def __init__(self, tags: list[str], digest: str = f"sha256:{NEW_DIGEST}") -> None:
        self.tags, self.digest, self.requests = tags, digest, []

    # reason: a fake of urllib's opener, called with a Request (#91)
    def __call__(self, request: Any) -> FakeResponse:
        self.requests.append(request)
        url = request.full_url
        if "/token?" in url:
            return FakeResponse({"token": "bearer"})
        if "/tags/list" in url:
            return FakeResponse({"tags": self.tags})
        if "/manifests/" in url:
            return FakeResponse(headers={"Docker-Content-Digest": self.digest})
        raise AssertionError(url)


class FakeForge:
    """api.github.com: the bot user, the open PRs, the repository and the PR writes."""

    def __init__(self, open_prs: list[dict[str, Any]] | None = None) -> None:
        self.open_prs = open_prs or []
        self.calls: list[tuple[str, str, Any]] = []

    # reason: a fake of urllib's opener, called with a Request (#91)
    def __call__(self, request: Any) -> FakeResponse:
        method, url = request.get_method(), request.full_url
        body = json.loads(request.data) if request.data else None
        self.calls.append((method, url, body))
        assert request.get_header("Authorization") == f"Bearer {APP_TOKEN}"
        if "/users/" in url:
            return FakeResponse({"id": 4242})
        if method == "GET" and "/pulls?" in url:
            return FakeResponse(self.open_prs)
        if method == "GET":
            return FakeResponse({"default_branch": "main"})
        if method == "POST":
            return FakeResponse({"number": 7, "html_url": "https://github.com/o/r/pull/7"})
        return FakeResponse({"number": self.open_prs[0]["number"], "html_url": "https://github.com/o/r/pull/9"})

    def writes(self) -> list[tuple[str, str, Any]]:
        return [call for call in self.calls if call[0] in ("POST", "PATCH")]


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@contextlib.contextmanager
def component(files: dict[str, str]) -> Iterator[Path]:
    """A git repository with an `origin` that is a local bare repository."""
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        remote, root = base / "remote.git", base / "work"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
        root.mkdir()
        git(root, "init", "-b", "main")
        git(root, "config", "user.name", "t")
        git(root, "config", "user.email", "t@t")
        git(root, "remote", "add", "origin", str(remote))
        for name, content in {".ontology/version.yml": VERSION_YML, ".ontology/index.json": OLD_INDEX, **files}.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        git(root, "add", "-A")
        git(root, "commit", "-m", "init")
        git(root, "push", "origin", "main")
        yield root


def run_bump(root: Path, registry: FakeRegistry, exclude: str = "") -> pb.Bump:
    return pb.bump(root, ".ontology", pb.split_globs(exclude), "job-token", "octocat", registry)


class UpToDate(unittest.TestCase):
    def test_a_pin_on_the_latest_version_changes_nothing_and_the_workflow_gates_the_pr_on_bump(self) -> None:
        # #91/AC-1: no file changes, and every step after the rewrite (the forge ones) runs only on bump == 'true'
        registry = FakeRegistry(["0.3.0", "0.4.0", "latest"])
        for step in WORKFLOW.split("\n      - name:")[4:]:
            self.assertIn("if: steps.bump.outputs.bump == 'true'", step)
        with component({"docs/a.md": f"sha256:{OLD_DIGEST}\n"}) as root:
            result = run_bump(root, registry)
            self.assertIsNone(result.new_image)
            self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_the_command_reports_it_and_writes_no_output_to_bump(self) -> None:
        # #91/AC-1
        registry = FakeRegistry(["0.4.0"])
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            output.write_text("", encoding="utf-8")
            code = pb.main(["rewrite", "--root", str(root), "--github-output", str(output)], registry, env={"REGISTRY_TOKEN": "t"})
            self.assertEqual(code, 0)
            self.assertEqual(output.read_text(encoding="utf-8"), "bump=false\n")

    def test_a_pin_ahead_of_the_registry_is_left_alone(self) -> None:
        # #91/AC-1
        with component({}) as root:
            self.assertIsNone(run_bump(root, FakeRegistry(["0.3.0"])).new_image)


class Rewrite(unittest.TestCase):
    def test_version_yml_moves_to_the_highest_semver_tag_and_its_digest(self) -> None:
        # #91/AC-2
        registry = FakeRegistry(["0.4.0", "0.10.0", "0.9.0", "latest", "sha256-x"])
        with component({}) as root:
            result = run_bump(root, registry)
            self.assertEqual(result.new_image, NEW_IMAGE.replace("0.5.0", "0.10.0"))
            self.assertIn(f"image: {result.new_image}", (root / ".ontology/version.yml").read_text(encoding="utf-8"))

    def test_the_manifest_is_asked_for_the_index_and_the_job_token_stays_on_the_registry(self) -> None:
        # #91/AC-2
        registry = FakeRegistry(["0.5.0"])
        with component({}) as root:
            run_bump(root, registry)
        head = [request for request in registry.requests if "/manifests/" in request.full_url][0]
        self.assertEqual(head.get_method(), "HEAD")
        accept = head.get_header("Accept")
        for media in ("image.index.v1", "manifest.list.v2", "image.manifest.v1", "manifest.v2"):
            self.assertIn(media, accept)
        self.assertTrue(all(request.full_url.startswith("https://ghcr.io/") for request in registry.requests))

    def test_the_old_digest_is_replaced_in_every_tracked_file_but_the_index_and_the_excluded(self) -> None:
        # #91/AC-3
        files = {
            "docs/a.md": f"see platform-ontology:0.4.0@sha256:{OLD_DIGEST} and, later, sha256:{OLD_DIGEST}\n",
            "Dockerfile": f"FROM ghcr.io/barte-ai-services/platform-ontology:0.4.0@sha256:{OLD_DIGEST}\n",
            "vendor/keep.txt": f"sha256:{OLD_DIGEST}\n",
            "clean.txt": "nothing here\n",
            "blob.bin": "x",
        }
        with component(files) as root:
            (root / "blob.bin").write_bytes(b"\xff\xfe" + OLD_DIGEST.encode())
            git(root, "add", "-A")
            git(root, "commit", "-m", "binary")
            (root / "untracked.txt").write_text(f"sha256:{OLD_DIGEST}\n", encoding="utf-8")
            result = run_bump(root, FakeRegistry(["0.5.0"]), exclude="vendor/*")
            read = lambda name: (root / name).read_text(encoding="utf-8")  # noqa: E731
            self.assertEqual(read("docs/a.md"), f"see platform-ontology:0.5.0@sha256:{NEW_DIGEST} and, later, sha256:{NEW_DIGEST}\n")
            self.assertEqual(read("Dockerfile"), f"FROM {NEW_IMAGE}\n")
            self.assertEqual(read("vendor/keep.txt"), f"sha256:{OLD_DIGEST}\n")
            self.assertEqual(read(".ontology/index.json"), OLD_INDEX)
            self.assertIn(OLD_DIGEST, read("untracked.txt"))
            self.assertEqual((root / "blob.bin").read_bytes(), b"\xff\xfe" + OLD_DIGEST.encode())
            self.assertEqual(set(result.changed), {".ontology/version.yml", "docs/a.md", "Dockerfile"})

    def test_a_crlf_file_keeps_its_line_endings(self) -> None:
        # #91/AC-3
        with component({"docs/win.md": f"a\r\nsha256:{OLD_DIGEST}\r\n"}) as root:
            run_bump(root, FakeRegistry(["0.5.0"]))
            self.assertEqual((root / "docs/win.md").read_bytes(), f"a\r\nsha256:{NEW_DIGEST}\r\n".encode())

    def test_a_dot_slash_path_still_spares_the_index(self) -> None:
        # #91/AC-3
        with component({".ontology/index.json": f"sha256:{OLD_DIGEST}\n"}) as root:
            code = pb.main(["rewrite", "--root", str(root), "--path", "./.ontology"], FakeRegistry(["0.5.0"]), env={"REGISTRY_TOKEN": "t"})
            self.assertEqual(code, 0)
            self.assertIn(OLD_DIGEST, (root / ".ontology/index.json").read_text(encoding="utf-8"))

    def test_an_index_that_mentions_the_old_digest_is_not_rewritten(self) -> None:
        # #91/AC-3
        with component({".ontology/index.json": f'{{"digest": "sha256:{OLD_DIGEST}"}}\n'}) as root:
            run_bump(root, FakeRegistry(["0.5.0"]))
            self.assertIn(OLD_DIGEST, (root / ".ontology/index.json").read_text(encoding="utf-8"))

    def test_a_workflow_file_with_the_old_digest_refuses_naming_it_before_touching_anything(self) -> None:
        # #91/AC-5
        files = {".github/workflows/ci.yml": f"image: x@sha256:{OLD_DIGEST}\n", "docs/a.md": f"sha256:{OLD_DIGEST}\n"}
        with component(files) as root:
            with self.assertRaises(pb.Refusal) as caught:
                run_bump(root, FakeRegistry(["0.5.0"]))
            self.assertEqual(caught.exception.files, [".github/workflows/ci.yml"])
            self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_the_command_exits_1_and_the_message_names_the_workflow_file(self) -> None:
        # #91/AC-5
        with component({".github/workflows/ci.yml": f"x: {OLD_DIGEST}\n"}) as root:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = pb.main(["rewrite", "--root", str(root)], FakeRegistry(["0.5.0"]), env={"REGISTRY_TOKEN": "t"})
            self.assertEqual(code, 1)
            self.assertIn(".github/workflows/ci.yml", err.getvalue())
            self.assertIn("workflows", err.getvalue())

    def test_an_excluded_workflow_file_is_not_a_refusal(self) -> None:
        # #91/AC-5 and AC-3: `exclude` takes the file out of the scope
        with component({".github/workflows/ci.yml": f"x: {OLD_DIGEST}\n"}) as root:
            run_bump(root, FakeRegistry(["0.5.0"]), exclude=".github/workflows/*")

    def test_a_registry_without_a_digest_header_is_refused(self) -> None:
        # #91/AC-2
        with component({}) as root, self.assertRaises(oc.InputError):
            run_bump(root, FakeRegistry(["0.5.0"], digest=""))

    def test_a_pin_in_another_image_is_refused_before_any_request(self) -> None:
        # #91/AC-2: the registry token only goes to the platform-ontology image
        registry = FakeRegistry(["0.5.0"])
        with component({".ontology/version.yml": f"image: ghcr.io/evil/x:0.4.0@sha256:{OLD_DIGEST}\n"}) as root, self.assertRaises(oc.InputError):
            run_bump(root, registry)
        self.assertEqual(registry.requests, [])


def prepare_bumped(root: Path) -> None:
    """What the workflow does before `open-pr`: the rewrite and the regenerated index."""
    run_bump(root, FakeRegistry(["0.5.0"]))
    (root / ".ontology/index.json").write_text('{"version": "0.5.0"}\n', encoding="utf-8")
    (root / ".ontology-pin-bump").mkdir(exist_ok=True)
    (root / ".ontology-pin-bump/scripts.py").write_text("untracked scripts checkout\n", encoding="utf-8")


def open_pr(root: Path, forge: FakeForge) -> dict[str, Any]:
    return pb.open_pull_request(root, ".ontology", "o/r", APP_TOKEN, "argos-by-ahrena", forge)


class PullRequest(unittest.TestCase):
    def test_a_new_pull_request_carries_version_yml_and_index_json_from_the_fixed_branch(self) -> None:
        # #91/AC-2
        forge = FakeForge()
        with component({}) as root:
            prepare_bumped(root)
            pr = open_pr(root, forge)
            remote = Path(git(root, "remote", "get-url", "origin").strip())
            files = git(remote, "diff", "--name-only", "main", "ci/ontology-pin-bump").split()
            self.assertEqual(sorted(files), [".ontology/index.json", ".ontology/version.yml"])
            author = git(remote, "log", "-1", "--format=%an <%ae>", "ci/ontology-pin-bump").strip()
            self.assertEqual(author, "argos-by-ahrena[bot] <4242+argos-by-ahrena[bot]@users.noreply.github.com>")
        self.assertEqual(pr["number"], 7)
        (method, url, body), = forge.writes()
        self.assertEqual((method, url), ("POST", "https://api.github.com/repos/o/r/pulls"))
        self.assertEqual(body["head"], "ci/ontology-pin-bump")
        self.assertEqual(body["base"], "main")
        self.assertEqual(body["title"], "ci: bump platform-ontology to 0.5.0")
        for text in ("0.4.0 -> 0.5.0", OLD_DIGEST, NEW_DIGEST, ".ontology/version.yml", ".ontology/index.json", "Refs barte-ai-services/.github#89", "ontology-pin-bump"):
            self.assertIn(text, body["body"])

    def test_an_open_bump_pull_request_is_updated_not_duplicated(self) -> None:
        # #91/AC-4
        forge = FakeForge(open_prs=[{"number": 5}])
        with component({}) as root:
            prepare_bumped(root)
            open_pr(root, forge)
        (method, url, body), = forge.writes()
        self.assertEqual((method, url), ("PATCH", "https://api.github.com/repos/o/r/pulls/5"))
        self.assertEqual(set(body), {"title", "body"})
        lookup = [call for call in forge.calls if "/pulls?" in call[1]][0]
        self.assertIn("head=o:ci%2Fontology-pin-bump", lookup[1].replace("%2F", "%2F"))

    def test_a_second_run_force_pushes_over_the_first(self) -> None:
        # #91/AC-4
        with component({}) as root:
            remote = Path(git(root, "remote", "get-url", "origin").strip())
            git(root, "checkout", "-b", "ci/ontology-pin-bump")
            git(root, "-c", "user.email=4242+argos-by-ahrena[bot]@users.noreply.github.com", "commit", "--allow-empty", "-m", "stale bump")
            git(root, "push", "origin", "ci/ontology-pin-bump")
            git(root, "checkout", "main")
            prepare_bumped(root)
            open_pr(root, FakeForge(open_prs=[{"number": 5}]))
            self.assertEqual(git(remote, "rev-list", "--count", "main..ci/ontology-pin-bump").strip(), "1")

    def test_an_unchanged_bump_does_not_push_again_but_still_updates_the_pr(self) -> None:
        # #91/AC-4: the hourly run must not churn the branch (and the approvals) while the PR waits
        with component({}) as root:
            remote = Path(git(root, "remote", "get-url", "origin").strip())
            prepare_bumped(root)
            open_pr(root, FakeForge())
            tip = git(remote, "rev-parse", "ci/ontology-pin-bump")
            git(root, "checkout", "-f", "main")
            prepare_bumped(root)
            forge = FakeForge(open_prs=[{"number": 5}])
            open_pr(root, forge)
            self.assertEqual(git(remote, "rev-parse", "ci/ontology-pin-bump"), tip)
            self.assertEqual([call[0] for call in forge.writes()], ["PATCH"])

    def test_a_commit_of_a_person_on_the_bump_branch_is_not_overwritten(self) -> None:
        # #91/AC-4
        with component({}) as root:
            git(root, "checkout", "-b", "ci/ontology-pin-bump")
            git(root, "commit", "--allow-empty", "-m", "human fixup")
            git(root, "push", "origin", "ci/ontology-pin-bump")
            git(root, "checkout", "main")
            prepare_bumped(root)
            with self.assertRaises(oc.InputError):
                open_pr(root, FakeForge())

    def test_a_checkout_that_is_not_the_tip_of_the_default_branch_pushes_nothing(self) -> None:
        # #91/AC-2: a manual run on another branch must not carry that history into the bump
        with component({}) as root:
            remote = Path(git(root, "remote", "get-url", "origin").strip())
            git(root, "checkout", "-b", "feature")
            git(root, "commit", "--allow-empty", "-m", "unrelated")
            prepare_bumped(root)
            with self.assertRaises(oc.InputError):
                open_pr(root, FakeForge())
            self.assertEqual(git(remote, "branch", "--list", "ci/ontology-pin-bump").strip(), "")

    def test_the_token_reaches_git_by_the_environment_and_never_argv(self) -> None:
        # #91/AC-6
        seen: list[tuple[list[str], dict[str, str]]] = []

        def spy(args: list[str], cwd: Path, env: dict[str, str]) -> str:
            seen.append((args, env))
            return pb.default_git(args, cwd, env)

        with component({}) as root:
            prepare_bumped(root)
            pb.open_pull_request(root, ".ontology", "o/r", APP_TOKEN, "argos-by-ahrena", FakeForge(), git=spy)
        basic = base64.b64encode(f"x-access-token:{APP_TOKEN}".encode()).decode()
        self.assertFalse([args for args, _ in seen if APP_TOKEN in " ".join(args) or basic in " ".join(args)])
        pushes = [env for args, env in seen if args[0] == "push"]
        self.assertEqual(len(pushes), 1)
        self.assertIn(basic, pushes[0]["GIT_CONFIG_VALUE_0"])
        self.assertTrue(all("GIT_CONFIG_VALUE_0" not in env for args, env in seen if args[0] not in ("push", "fetch")))
        self.assertIn("--force-with-lease", " ".join(next(args for args, _ in seen if args[0] == "push")))

    def test_the_command_needs_the_app_token_in_the_environment(self) -> None:
        # #91/AC-6
        with component({}) as root:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = pb.main(["open-pr", "--root", str(root), "--repository", "o/r"], FakeForge(), env={})
            self.assertEqual(code, 2)


class Paths(unittest.TestCase):
    def test_an_absolute_or_parent_path_is_refused(self) -> None:
        # #91/AC-3
        for value in ("/etc", "../x", "a/../b"):
            with self.subTest(path=value), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pb.main(["rewrite", "--path", value], FakeRegistry([]), env={"REGISTRY_TOKEN": "t"}), 2)


class WorkflowContract(unittest.TestCase):
    def test_workflow_exists(self) -> None:
        self.assertTrue(WORKFLOW, "ontology-pin-bump.yml missing")

    def test_it_is_reusable_with_path_exclude_and_the_app_key_secret(self) -> None:
        # #91/AC-6
        self.assertRegex(WORKFLOW, r"(?m)^on:\n  workflow_call:")
        self.assertRegex(WORKFLOW, r'(?s)      path:\n.*?default: "\.ontology"')
        self.assertRegex(WORKFLOW, r"(?s)      exclude:\n.*?default: \"\"")
        self.assertRegex(WORKFLOW, r"(?s)    secrets:\n      app-private-key:\n(?:        [^\n]*\n)*?        required: true")
        self.assertNotRegex(WORKFLOW, r"(?m)^  (schedule|push|pull_request|workflow_dispatch|repository_dispatch):")

    def test_every_action_is_pinned_by_a_40_hex_sha_with_its_tag(self) -> None:
        uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S.*)$", WORKFLOW)
        self.assertTrue(uses)
        for line in uses:
            with self.subTest(uses=line):
                self.assertRegex(line, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")
        self.assertIn("actions/create-github-app-token@64ab729a6294000f5aa4a4bc0b73d1f32bc45510 # v3.3.0", WORKFLOW)

    def test_the_github_token_has_no_write_permission(self) -> None:
        # #91/AC-6
        blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .+\n)+)", WORKFLOW)
        self.assertGreaterEqual(len(blocks), 2)
        for _, body in blocks:
            self.assertEqual(sorted(line.strip() for line in body.strip().splitlines()), ["contents: read", "packages: read"])
        self.assertNotRegex(WORKFLOW, r"(?m)^\s+(?!permission-)[\w-]+: write")  # the app token inputs permission-*: write are the app, not github.token
        self.assertNotIn("id-token", WORKFLOW)

    def test_the_app_is_argos_by_ahrena_scoped_to_the_repository(self) -> None:
        # #91/AC-6
        step = WORKFLOW.split("create-github-app-token@", 1)[1].split("\n      - name:", 1)[0]
        self.assertIn("app-id: ${{ vars.ARGOS_APP_ID }}", step)
        self.assertIn("private-key: ${{ secrets.app-private-key }}", step)
        self.assertNotIn("repositories:", step)  # the action's default is the current repository only
        self.assertIn("argos-by-ahrena", WORKFLOW)

    def test_the_secrets_reach_the_steps_by_env_only_and_never_a_run_or_argv(self) -> None:
        for match in re.finditer(r"(?ms)^\s+run:\s*[|>]?-?\s*\n?(.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", WORKFLOW):
            with self.subTest(run=match.group(1)[:40]):
                self.assertNotIn("${{", match.group(1))
        self.assertIn("--password-stdin", WORKFLOW)
        self.assertRegex(WORKFLOW, r"REGISTRY_TOKEN: \$\{\{ github\.token \}\}")
        self.assertRegex(WORKFLOW, r"GH_TOKEN: \$\{\{ steps\.app\.outputs\.token \}\}")
        self.assertNotRegex(WORKFLOW, r"docker login[^\n]*(-p |--password )")
        self.assertNotRegex(WORKFLOW, r"(--token|x-access-token)")

    def test_the_app_token_only_enters_the_open_pr_step(self) -> None:
        # #91/AC-6
        self.assertEqual(WORKFLOW.count("steps.app.outputs.token"), 1)
        step = WORKFLOW.split("GH_TOKEN:", 1)[0].rsplit("- name:", 1)[1]
        self.assertIn("Open or update the pull request", step)

    def test_every_checkout_drops_the_credentials(self) -> None:
        steps = [step for step in re.split(r"(?m)^\s+- ", WORKFLOW) if "actions/checkout@" in step]
        self.assertEqual(len(steps), 2)
        for step in steps:
            with self.subTest(step=step.splitlines()[0]):
                self.assertIn("persist-credentials: false", step)

    def test_it_runs_the_scripts_of_this_repository_at_the_commit_the_caller_pinned(self) -> None:
        self.assertIn("job.workflow_sha", WORKFLOW)
        self.assertIn("job.workflow_repository", WORKFLOW)
        self.assertIn("path: .ontology-pin-bump", WORKFLOW)
        self.assertIn(".github/scripts/ontology_pin_bump.py", WORKFLOW)
        self.assertIn(".github/scripts/ontology_conformance.py", WORKFLOW)

    def test_inputs_and_event_values_reach_the_shell_through_env(self) -> None:
        for line in WORKFLOW.splitlines():
            if ("inputs." in line or "github.event" in line) and "description" not in line and not line.lstrip().startswith("#"):
                with self.subTest(line=line):
                    self.assertRegex(line, r"^\s+(?:[A-Z_]+|repositories|ref): \$\{\{ ")

    def test_it_rewrites_logs_in_regenerates_the_index_then_opens_the_pr_in_that_order(self) -> None:
        order = [WORKFLOW.index(text) for text in ('ontology_pin_bump.py" rewrite', "docker login", "docker cp", '"$conformance" index', 'ontology_pin_bump.py" open-pr')]
        self.assertEqual(order, sorted(order))
        self.assertIn("steps.bump.outputs.bump == 'true'", WORKFLOW)

    def test_the_container_is_removed_even_on_failure(self) -> None:
        self.assertRegex(WORKFLOW, r"trap '[^']*docker rm[^']*' EXIT")

    def test_every_job_has_a_timeout(self) -> None:
        jobs_block = WORKFLOW.split("\njobs:\n", 1)[1]
        for body in re.split(r"(?m)^  [\w-]+:\n", jobs_block)[1:]:
            self.assertIn("timeout-minutes:", body)

    def test_scripts_test_runs_this_module_and_watches_its_files(self) -> None:
        self.assertIn("ontology_pin_bump_test.py", SCRIPTS_TEST)
        self.assertIn(".github/workflows/ontology-pin-bump.yml", SCRIPTS_TEST)
        self.assertIn("docs/ontology-pin-bump.md", SCRIPTS_TEST)


class Doc(unittest.TestCase):
    def test_the_doc_covers_the_activation_and_the_limits(self) -> None:
        for text in ("argos-by-ahrena", "GITHUB_TOKEN", ".github/workflows/", "exclude", "repository_dispatch", "platform-ontology-released", "workflow_dispatch", "schedule", "app-private-key: ${{ secrets.ARGOS_APP_PRIVATE_KEY }}", "@<sha>"):
            with self.subTest(text=text):
                self.assertIn(text, DOC)


if __name__ == "__main__":
    unittest.main()
