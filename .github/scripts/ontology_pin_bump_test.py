"""The ontology pin bump of a component (barte-ai-services/.github#89, plan #91): the script and the reusable workflow.

Offline: the registry and the forge are fakes injected into the script, and the repositories are temporary git
repositories whose `origin` is a local bare one.

    python3 -m unittest discover -s .github/scripts -p ontology_pin_bump_test.py -v
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from email.message import Message
from pathlib import Path
from typing import Any, TypeVar, cast

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import ontology_conformance as oc  # noqa: E402  (after the path insert)
import ontology_pin_bump as pb  # noqa: E402
import ontology_wheels as ow  # noqa: E402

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
INPUT = "post-rewrite-script"
REWRITE_JOB = "rewrite"
OPEN_PR_JOB = "open-pr"
VALIDATE_STEP = "Validate the post-rewrite script of the caller"
HOOK_STEP = "Run the post-rewrite script of the caller"
PATCH_STEP = "Write the patch of the tracked files"
UPLOAD_STEP = "Upload the patch"
DOWNLOAD_STEP = "Download the patch"
APPLY_STEP = "Validate and apply the patch"
APP_STEP = "Token of the argos-by-ahrena app"
OPEN_PR_STEP = "Open or update the pull request"
ARTIFACT = "ontology-pin-bump-patch"
UPLOAD_ACTION = "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2"
DOWNLOAD_ACTION = "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2"


def temp_dir_runs_scripts() -> bool:
    """The tests below execute scripts they write to the temp dir; some sandboxes mount it noexec (set TMPDIR then)."""
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "probe.sh"
        probe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        probe.chmod(0o755)
        try:
            return subprocess.run([str(probe)], capture_output=True).returncode == 0
        except PermissionError:
            return False


RUNS_SCRIPTS = unittest.skipUnless(temp_dir_runs_scripts(), "the temp dir is mounted noexec: set TMPDIR to a folder that runs scripts")


class FakeResponse:
    def __init__(self, body: Any = b"", headers: dict[str, str] | None = None) -> None:  # reason: a canned response body is bytes, str or a decoded object (#148)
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


BOT_EMAIL = "4242+argos-by-ahrena[bot]@users.noreply.github.com"
REPO_API = "https://api.github.com/repos/o/r"
BRANCH_REF = "refs/heads/ci/ontology-pin-bump"
FIXED_DATE = "2026-01-01T00:00:00Z"
IDENTITY_FIELDS = {"author", "committer", "signature"}
# reason: the JSON the fake forge answers, untyped by design (#148)
Json = dict[str, Any]
# reason: a request payload the fake forge records: JSON, or None for a GET (#148)
Body = Any


def http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "forge answer", Message(), None)


class FakeGitData:
    """The git data API of the fake forge, backed by the bare `origin` of the test (`attach`).

    Blobs, trees and commits are real objects: a tree id is the content hash a real forge would give, and the bytes of a
    blob come back as they went in. Like the forge, it fills the identity of a commit made with an app token and signs
    it, and it signs nothing when the request names an author, a committer or a signature of its own. `signed=False`
    is a forge that does not sign.
    """

    def __init__(self, signed: bool) -> None:
        self.signed = signed
        self.remote: Path | None = None
        self.verified: dict[str, bool] = {}
        # runs right after a commit is created: the moment a concurrent push can land between the lease read and the ref update (#148)
        self.after_commit: Callable[[], None] | None = None

    def attach(self, remote: Path) -> None:
        self.remote = remote

    def run_git(self, *args: str, env: dict[str, str] | None = None, data: bytes | None = None) -> str:
        assert self.remote is not None, "the forge needs the bare origin of the test: attach() it"
        result = subprocess.run(["git", "-C", str(self.remote), *args], input=data, capture_output=True, env={**os.environ, **(env or {})})
        assert result.returncode == 0, result.stderr.decode()
        return result.stdout.decode().strip()

    def ref(self, name: str) -> str | None:
        assert self.remote is not None
        done = subprocess.run(["git", "-C", str(self.remote), "rev-parse", "--verify", "-q", name], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    def commit_json(self, sha: str) -> Json:
        tree, name, email = self.run_git("show", "-s", "--format=%T%n%an%n%ae", sha).split("\n")
        verified = self.verified.get(sha, False)
        return {
            "sha": sha,
            "tree": {"sha": tree},
            "author": {"name": name, "email": email},
            "verification": {"verified": verified, "reason": "valid" if verified else "unsigned"},
        }

    def handle(self, method: str, url: str, rest: str, body: Body) -> FakeResponse:
        if method == "GET" and rest.startswith("ref/"):
            sha = self.ref("refs/" + rest[len("ref/"):])
            if sha is None:
                raise http_error(url, 404)
            return FakeResponse({"ref": "refs/" + rest[len("ref/"):], "object": {"sha": sha, "type": "commit"}})
        if method == "GET" and rest.startswith("commits/"):
            return FakeResponse(self.commit_json(rest[len("commits/"):]))
        if rest == "blobs":
            assert body["encoding"] == "base64"
            return FakeResponse({"sha": self.run_git("hash-object", "-w", "--stdin", data=base64.b64decode(body["content"]))})
        if rest == "trees":
            return FakeResponse({"sha": self.make_tree(body)})
        if rest == "commits":
            return FakeResponse(self.make_commit(body))
        if method == "POST" and rest == "refs":
            if self.ref(body["ref"]) is not None:
                raise http_error(url, 422)
            self.run_git("update-ref", body["ref"], body["sha"])
            return FakeResponse({"ref": body["ref"], "object": {"sha": body["sha"]}})
        if method == "PATCH" and rest.startswith("refs/"):
            self.run_git("update-ref", "refs/" + rest[len("refs/"):], body["sha"])
            return FakeResponse({"object": {"sha": body["sha"]}})
        raise AssertionError(f"{method} {url}")

    def make_tree(self, body: Json) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index"), "GIT_WORK_TREE": tmp}
            self.run_git("read-tree", body["base_tree"], env=env)
            for entry in body["tree"]:
                assert entry["type"] == "blob" and set(entry) == {"path", "mode", "type", "sha"}
                if entry["sha"] is None:
                    self.run_git("update-index", "--force-remove", "--", entry["path"], env=env)
                else:
                    self.run_git("update-index", "--add", "--cacheinfo", f"{entry['mode']},{entry['sha']},{entry['path']}", env=env)
            return self.run_git("write-tree", env=env)

    def make_commit(self, body: Json) -> Json:
        identity = {"GIT_AUTHOR_NAME": "argos-by-ahrena[bot]", "GIT_AUTHOR_EMAIL": BOT_EMAIL, "GIT_AUTHOR_DATE": FIXED_DATE}
        env = {**identity, **{key.replace("AUTHOR", "COMMITTER"): value for key, value in identity.items()}}
        parents = [flag for parent in body["parents"] for flag in ("-p", parent)]
        sha = self.run_git("commit-tree", body["tree"], *parents, "-m", body["message"], env=env)
        self.verified[sha] = self.signed and not (IDENTITY_FIELDS & set(body))
        if self.after_commit is not None:
            self.after_commit()
        return self.commit_json(sha)

class FakeForge:
    """api.github.com: the bot user, the open PRs, the repository, the PR writes and, through `data`, the git data API."""

    def __init__(self, open_prs: list[Json] | None = None, signed: bool = True) -> None:
        self.open_prs = open_prs or []
        self.calls: list[tuple[str, str, Body]] = []
        self.data = FakeGitData(signed)

    # reason: a fake of urllib's opener, called with a Request (#91)
    def __call__(self, request: Any) -> FakeResponse:
        method, url = request.get_method(), request.full_url
        body = json.loads(request.data) if request.data else None
        self.calls.append((method, url, body))
        assert request.get_header("Authorization") == f"Bearer {APP_TOKEN}"
        if "/users/" in url:
            return FakeResponse({"id": 4242})
        if "/git/" in url:
            return self.data.handle(method, url, url.split("/git/", 1)[1], body)
        if method == "GET" and "/pulls?" in url:
            return FakeResponse(self.open_prs)
        if method == "GET":
            return FakeResponse({"default_branch": "main"})
        if method == "POST":
            return FakeResponse({"number": 7, "html_url": "https://github.com/o/r/pull/7"})
        return FakeResponse({"number": self.open_prs[0]["number"], "html_url": "https://github.com/o/r/pull/9"})

    def writes(self) -> list[tuple[str, str, Body]]:
        return [call for call in self.calls if call[0] in ("POST", "PATCH")]

    def pr_writes(self) -> list[tuple[str, str, Body]]:
        return [call for call in self.writes() if "/pulls" in call[1]]

    def git_writes(self) -> list[tuple[str, str, Body]]:
        """The writes to the git data API, as (method, path under the repository, payload)."""
        return [(method, url.removeprefix(REPO_API), body) for method, url, body in self.writes() if "/git/" in url]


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


def add_file(root: Path, name: str, content: str = "#!/bin/sh\nexit 0\n", executable: bool = True) -> None:
    """Track a regular file of the caller, executable by default (git mode 100755)."""
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755 if executable else 0o644)
    git(root, "add", name)
    git(root, "commit", "-m", f"add {name}")


def jobs() -> dict[str, str]:
    """The text of each job of the workflow, by id, in file order."""
    if "\njobs:\n" not in WORKFLOW:
        return {}
    parts = re.split(r"(?m)^  ([\w-]+):\n", WORKFLOW.split("\njobs:\n", 1)[1])
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def job_text(job: str) -> str:
    try:
        return jobs()[job]
    except KeyError:
        raise AssertionError(f"no job named {job!r}") from None


def steps(job: str) -> list[str]:
    """The text of each step of the job, in order (the first element is the job's keys)."""
    return job_text(job).split("\n      - name:")


def step_names(job: str) -> list[str]:
    return [step.lstrip().splitlines()[0] for step in steps(job)[1:]]


def step_text(name: str) -> str:
    for job in jobs():
        for step in steps(job)[1:]:
            if step.lstrip().startswith(name):
                return step
    raise AssertionError(f"no step named {name!r}")


def step_env(step: str) -> dict[str, str]:
    block = re.search(r"(?ms)^        env:\n((?:          .+\n)+)", step + "\n")
    return dict(re.findall(r"(?m)^          ([\w-]+): (.*)$", block.group(1))) if block else {}


def run_block(step: str) -> str:
    body = step.split("        run: |\n", 1)[1]
    return "\n".join(line[10:] for line in body.splitlines())


class UpToDate(unittest.TestCase):
    def test_a_pin_on_the_latest_version_changes_nothing_and_the_workflow_gates_the_pr_on_bump(self) -> None:
        # #91/AC-1 and #126/AC-1: no file changes; every step after the rewrite runs only on bump == 'true', and the job that
        # opens the pull request (and holds the app key) is skipped unless the first one reports a bump (#126)
        registry = FakeRegistry(["0.3.0", "0.4.0", "latest"])
        names = step_names(REWRITE_JOB)
        after_rewrite = steps(REWRITE_JOB)[1:][names.index("Compare the pin with the latest published version and rewrite it") + 1 :]
        for step in after_rewrite:
            self.assertIn("if: steps.bump.outputs.bump == 'true'", step)  # #126: the hook step adds `&& inputs.<input> != ''`
        self.assertIn("    if: needs.rewrite.outputs.bump == 'true'\n", job_text(OPEN_PR_JOB))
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


def origin(root: Path) -> Path:
    return Path(git(root, "remote", "get-url", "origin").strip())


def open_pr(root: Path, forge: FakeForge, runner: pb.GitRunner = pb.default_git) -> Json:
    forge.data.attach(origin(root))
    return pb.open_pull_request(root, ".ontology", "o/r", APP_TOKEN, "argos-by-ahrena", forge, git=runner)


def plant_foreign_commit(remote: Path, branch: str, email: str = "someone@example.com") -> str:
    """A commit that is not the app's (or, with its email, one the old local-commit run left) on `branch` of the bare origin."""
    tree = git(remote, "rev-parse", "main^{tree}").strip()
    sha = git(remote, "-c", f"user.email={email}", "-c", "user.name=p", "commit-tree", tree, "-p", "main", "-m", "planted").strip()
    git(remote, "update-ref", f"refs/heads/{branch}", sha)
    return sha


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
        (method, url, body), = forge.pr_writes()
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
        (method, url, body), = forge.pr_writes()
        self.assertEqual((method, url), ("PATCH", "https://api.github.com/repos/o/r/pulls/5"))
        self.assertEqual(set(body), {"title", "body"})
        lookup = [call for call in forge.calls if "/pulls?" in call[1]][0]
        self.assertIn("head=o:ci%2Fontology-pin-bump", lookup[1].replace("%2F", "%2F"))

    def test_a_second_run_replaces_the_bump_commit_of_the_first_with_a_single_one(self) -> None:
        # #91/AC-4, migrated by #148/AC-3: the stale commit is one the old local-commit run left, by the app's email
        with component({}) as root:
            remote = origin(root)
            plant_foreign_commit(remote, "ci/ontology-pin-bump", BOT_EMAIL)
            prepare_bumped(root)
            open_pr(root, FakeForge(open_prs=[{"number": 5}]))
            self.assertEqual(git(remote, "rev-list", "--count", "main..ci/ontology-pin-bump").strip(), "1")

    def test_an_unchanged_bump_publishes_nothing_again_but_still_updates_the_pr(self) -> None:
        # #91/AC-4, and #148/AC-3: the hourly run must not churn the branch (and the approvals) while the PR waits
        with component({}) as root:
            remote = origin(root)
            prepare_bumped(root)
            open_pr(root, FakeForge())
            tip = git(remote, "rev-parse", "ci/ontology-pin-bump")
            git(root, "checkout", "-f", "main")
            prepare_bumped(root)
            forge = FakeForge(open_prs=[{"number": 5}])
            open_pr(root, forge)
            self.assertEqual(git(remote, "rev-parse", "ci/ontology-pin-bump"), tip)
            self.assertEqual(forge.git_writes(), [])  # no blob, tree, commit or ref (#148/AC-3)
            self.assertEqual([call[0] for call in forge.writes()], ["PATCH"])

    def test_a_commit_of_a_person_on_the_bump_branch_is_not_overwritten(self) -> None:
        # #91/AC-4, and #148/AC-3: the lease refuses a tip that is not the app's, before any write
        forge = FakeForge()
        with component({}) as root:
            tip = plant_foreign_commit(origin(root), "ci/ontology-pin-bump")
            prepare_bumped(root)
            with self.assertRaises(oc.InputError):
                open_pr(root, forge)
            self.assertEqual(git(origin(root), "rev-parse", "ci/ontology-pin-bump").strip(), tip)
        self.assertEqual(forge.writes(), [])

    def test_a_checkout_that_is_not_the_tip_of_the_default_branch_publishes_nothing(self) -> None:
        # #91/AC-2, and #148/AC-3: a manual run on another branch must not carry that history into the bump
        forge = FakeForge()
        with component({}) as root:
            git(root, "checkout", "-b", "feature")
            git(root, "commit", "--allow-empty", "-m", "unrelated")
            prepare_bumped(root)
            with self.assertRaises(oc.InputError):
                open_pr(root, forge)
            self.assertEqual(git(origin(root), "branch", "--list", "ci/ontology-pin-bump").strip(), "")
        self.assertEqual(forge.writes(), [])

    def test_a_default_branch_that_moved_after_the_checkout_publishes_nothing(self) -> None:
        # #148/AC-3: the tip of the default branch is read through the API, and the commit's parent is that sha
        forge = FakeForge()
        with component({}) as root:
            prepare_bumped(root)
            tree = git(root, "rev-parse", "HEAD^{tree}").strip()
            moved = git(origin(root), "-c", "user.email=p@p", "-c", "user.name=p", "commit-tree", tree, "-p", "main", "-m", "moved").strip()
            git(origin(root), "update-ref", "refs/heads/main", moved)
            with self.assertRaises(oc.InputError):
                open_pr(root, forge)
        self.assertEqual(forge.writes(), [])

    def test_git_does_local_work_only_and_the_token_goes_to_the_api_alone(self) -> None:
        # #91/AC-6, migrated by #148/AC-1: no fetch, no push, no commit; the token is in no git argument or environment
        seen: list[tuple[list[str], dict[str, str]]] = []

        def spy(args: list[str], cwd: Path, env: dict[str, str]) -> str:
            seen.append((args, env))
            return pb.default_git(args, cwd, env)

        with component({}) as root:
            prepare_bumped(root)
            open_pr(root, FakeForge(), spy)
        self.assertTrue(seen)
        self.assertEqual({args[0] for args, _ in seen} - {"show", "add", "diff", "rev-parse", "ls-files", "write-tree"}, set())
        self.assertFalse([1 for args, env in seen if APP_TOKEN in " ".join(args) or APP_TOKEN in " ".join(env.values())])
        self.assertFalse(hasattr(pb, "push_env"))

    def test_the_command_needs_the_app_token_in_the_environment(self) -> None:
        # #91/AC-6
        with component({}) as root:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = pb.main(["open-pr", "--root", str(root), "--repository", "o/r"], FakeForge(), env={})
            self.assertEqual(code, 2)


class PublishedThroughTheApi(unittest.TestCase):
    """#148: the bump commit is created by the forge with the app token, which signs it; git never commits or pushes."""

    def test_a_new_branch_is_a_blob_per_file_a_tree_on_the_base_one_commit_and_a_created_ref(self) -> None:
        """#148/AC-1 and #148/AC-3: the commit is parented on the base, carries no identity of its own, and the ref is created"""
        forge = FakeForge()
        with component({}) as root:
            prepare_bumped(root)
            base = head(root)
            open_pr(root, forge)
            remote = origin(root)
            tip = git(remote, "rev-parse", "ci/ontology-pin-bump").strip()
            self.assertEqual(git(remote, "rev-list", "--parents", "-1", tip).split(), [tip, base])
            self.assertEqual(git(remote, "rev-list", "--count", "main..ci/ontology-pin-bump").strip(), "1")
            self.assertEqual(head(root), base)  # no local commit, no local branch (#148)
            self.assertEqual(git(root, "branch", "--list", "ci/*").strip(), "")
            tree = git(remote, "rev-parse", f"{tip}^{{tree}}").strip()
            base_tree = git(root, "rev-parse", "HEAD^{tree}").strip()
        calls = forge.git_writes()
        self.assertEqual([(method, path) for method, path, _ in calls], [("POST", "/git/blobs")] * 2 + [("POST", "/git/trees"), ("POST", "/git/commits"), ("POST", "/git/refs")])
        _, _, trees, commit, ref = calls
        self.assertEqual(trees[2]["base_tree"], base_tree)
        self.assertEqual(sorted(entry["path"] for entry in trees[2]["tree"]), [".ontology/index.json", ".ontology/version.yml"])
        self.assertEqual(set(commit[2]), {"message", "tree", "parents"})  # no author, committer or signature: the forge fills and signs (#148/AC-1)
        self.assertEqual((commit[2]["tree"], commit[2]["parents"]), (tree, [base]))
        message = commit[2]["message"]
        self.assertTrue(message.startswith("ci: bump platform-ontology to 0.5.0\n\nRefs barte-ai-services/.github#89\n\n"))
        self.assertTrue(message.endswith(f"Co-Authored-By: argos-by-ahrena[bot] <{BOT_EMAIL}>\n"))
        self.assertEqual(ref[2], {"ref": BRANCH_REF, "sha": tip})

    def test_an_existing_branch_is_moved_by_a_forced_patch_to_one_commit_on_the_base(self) -> None:
        """#148/AC-3: a stale bump commit is replaced, not stacked; the ref is patched with force, not created"""
        forge = FakeForge(open_prs=[{"number": 5}])
        with component({}) as root:
            stale = plant_foreign_commit(origin(root), "ci/ontology-pin-bump", BOT_EMAIL)
            prepare_bumped(root)
            base = head(root)
            open_pr(root, forge)
            remote = origin(root)
            tip = git(remote, "rev-parse", "ci/ontology-pin-bump").strip()
            self.assertNotEqual(tip, stale)
            self.assertEqual(git(remote, "rev-list", "--parents", "-1", tip).split(), [tip, base])
        *_, (method, path, body) = forge.git_writes()
        self.assertEqual((method, path, body), ("PATCH", "/git/refs/heads/ci/ontology-pin-bump", {"sha": tip, "force": True}))
        self.assertNotIn("/git/refs", [path for _, path, _ in forge.git_writes()])

    def test_the_tip_the_lease_read_is_the_only_one_the_ref_update_overwrites(self) -> None:
        """#148/AC-3: a push that lands between the lease read and the update is not overwritten"""
        forge = FakeForge()
        with component({}) as root:
            remote = origin(root)
            plant_foreign_commit(remote, "ci/ontology-pin-bump", BOT_EMAIL)
            intruder: list[str] = []
            forge.data.after_commit = lambda: intruder.append(plant_foreign_commit(remote, "ci/ontology-pin-bump", "someone@example.com"))
            prepare_bumped(root)
            with self.assertRaises(oc.InputError):
                open_pr(root, forge)
            self.assertEqual(git(remote, "rev-parse", "ci/ontology-pin-bump").strip(), intruder[0])
        self.assertNotIn("PATCH", [method for method, _, _ in forge.git_writes()])
        self.assertEqual(forge.pr_writes(), [])

    def test_a_branch_that_appears_after_the_lease_read_is_not_overwritten_by_the_create(self) -> None:
        """#148/AC-3: the branch was absent when read; creating the ref over one that appeared meanwhile fails"""
        forge = FakeForge()
        with component({}) as root:
            remote = origin(root)
            intruder: list[str] = []
            forge.data.after_commit = lambda: intruder.append(plant_foreign_commit(remote, "ci/ontology-pin-bump"))
            prepare_bumped(root)
            with self.assertRaises(oc.InputError):
                open_pr(root, forge)
            self.assertEqual(git(remote, "rev-parse", "ci/ontology-pin-bump").strip(), intruder[0])
        self.assertEqual(forge.pr_writes(), [])

    def test_a_commit_the_forge_did_not_verify_never_moves_the_ref(self) -> None:
        """#148/AC-1: fail closed, an unsigned bump is never published"""
        forge = FakeForge(signed=False)
        with component({}) as root:
            prepare_bumped(root)
            with self.assertRaises(oc.InputError) as caught:
                open_pr(root, forge)
            self.assertEqual(git(origin(root), "branch", "--list", "ci/ontology-pin-bump").strip(), "")
        self.assertIn("assin", caught.exception.kind)
        self.assertNotIn("/git/refs", [path for _, path, _ in forge.git_writes()])
        self.assertEqual(forge.pr_writes(), [])

    def test_an_unverified_commit_does_not_move_an_existing_branch_either(self) -> None:
        """#148/AC-1"""
        forge = FakeForge(signed=False)
        with component({}) as root:
            stale = plant_foreign_commit(origin(root), "ci/ontology-pin-bump", BOT_EMAIL)
            prepare_bumped(root)
            with self.assertRaises(oc.InputError):
                open_pr(root, forge)
            self.assertEqual(git(origin(root), "rev-parse", "ci/ontology-pin-bump").strip(), stale)
        self.assertNotIn("PATCH", [method for method, _, _ in forge.git_writes()])

    def test_a_deleted_file_is_a_tree_entry_without_a_sha_and_is_gone_from_the_branch(self) -> None:
        """#148/AC-3 and #148/AC-4"""
        forge = FakeForge()
        with component({"src/gone.txt": "bye\n"}) as root:
            prepare_bumped(root)
            (root / "src/gone.txt").unlink()
            open_pr(root, forge)
            files = git(origin(root), "ls-tree", "-r", "--name-only", "ci/ontology-pin-bump").split()
        (trees,) = [body for _, path, body in forge.git_writes() if path == "/git/trees"]
        self.assertIn({"path": "src/gone.txt", "mode": "100644", "type": "blob", "sha": None}, trees["tree"])
        self.assertNotIn("src/gone.txt", files)
        self.assertIn(".ontology/version.yml", files)

    def test_a_binary_file_arrives_with_the_exact_bytes_as_a_base64_blob(self) -> None:
        """#148/AC-4: the wheel is binary; line endings and NUL bytes must survive the trip"""
        old, new = bytes(range(256)) + b"\r\n\x00PK", bytes(range(255, -1, -1)) + b"\r\n\x00PK\x03\x04"
        forge = FakeForge()
        with component({}) as root:
            commit_files(root, {"data/blob.bin": old})
            prepare_bumped(root)
            (root / "data/blob.bin").write_bytes(new)
            open_pr(root, forge)
            stored = subprocess.run(["git", "cat-file", "blob", "ci/ontology-pin-bump:data/blob.bin"], cwd=origin(root), capture_output=True, check=True).stdout
        sent = [body for _, path, body in forge.git_writes() if path == "/git/blobs"]
        self.assertIn({"content": base64.b64encode(new).decode(), "encoding": "base64"}, sent)
        self.assertEqual(stored, new)

    def test_the_executable_bit_is_the_mode_of_the_tree_entry(self) -> None:
        """#148/AC-4: a rewritten script stays 100755, and a file that only gained the bit gets it"""
        forge = FakeForge()
        with component({"tools/plain.txt": "plain\n"}) as root:
            add_file(root, "tools/run.sh", "#!/bin/sh\necho old\n")
            git(root, "push", "origin", "main")
            prepare_bumped(root)
            (root / "tools/run.sh").write_text("#!/bin/sh\necho new\n", encoding="utf-8")
            (root / "tools/plain.txt").chmod(0o755)
            open_pr(root, forge)
            modes = git(origin(root), "ls-tree", "-r", "ci/ontology-pin-bump", "tools/").splitlines()
        (trees,) = [body for _, path, body in forge.git_writes() if path == "/git/trees"]
        sent = {entry["path"]: entry["mode"] for entry in trees["tree"]}
        self.assertEqual((sent["tools/run.sh"], sent["tools/plain.txt"], sent[".ontology/version.yml"]), ("100755", "100755", "100644"))
        self.assertEqual(sorted(line.split()[0] for line in modes), ["100755", "100755"])


class Paths(unittest.TestCase):
    def test_an_absolute_or_parent_path_is_refused(self) -> None:
        # #91/AC-3
        for value in ("/etc", "../x", "a/../b"):
            with self.subTest(path=value), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pb.main(["rewrite", "--path", value], FakeRegistry([]), env={"REGISTRY_TOKEN": "t"}), 2)


class PostRewriteChanges(unittest.TestCase):
    def test_a_tracked_file_the_script_changed_is_in_the_commit_and_the_pr_body_but_a_new_file_is_not(self) -> None:
        # #126/AC-3
        forge = FakeForge()
        with component({"src/generated.txt": "before\n", "src/gone.txt": "bye\n"}) as root:
            prepare_bumped(root)
            (root / "src/generated.txt").write_text("after the script\n", encoding="utf-8")  # #126: what the caller's script does
            (root / "src/gone.txt").unlink()
            (root / "src/created.txt").write_text("new and untracked\n", encoding="utf-8")
            open_pr(root, forge)
            remote = Path(git(root, "remote", "get-url", "origin").strip())
            files = git(remote, "diff", "--name-only", "main", "ci/ontology-pin-bump").split()
        self.assertEqual(sorted(files), [".ontology/index.json", ".ontology/version.yml", "src/generated.txt", "src/gone.txt"])
        (_, _, body), = forge.pr_writes()
        for name in ("src/generated.txt", "src/gone.txt"):
            self.assertIn(f"- `{name}`", body["body"])
        self.assertNotIn("src/created.txt", body["body"])

    def test_without_a_script_the_commit_holds_only_what_it_holds_today(self) -> None:
        # #126/AC-1
        with component({"src/other.txt": "x\n"}) as root:
            prepare_bumped(root)
            open_pr(root, FakeForge())
            remote = Path(git(root, "remote", "get-url", "origin").strip())
            files = git(remote, "diff", "--name-only", "main", "ci/ontology-pin-bump").split()
        self.assertEqual(sorted(files), [".ontology/index.json", ".ontology/version.yml"])

    def test_a_change_under_workflows_is_refused_naming_the_file_and_nothing_is_published(self) -> None:
        # #126/AC-3 and AC-6: the app has no `workflows` permission, so its push would fail; say it before
        forge = FakeForge()
        with component({".github/workflows/ci.yml": "on: push\n"}) as root:
            remote = origin(root)
            prepare_bumped(root)
            (root / ".github/workflows/ci.yml").write_text("on: pull_request\n", encoding="utf-8")
            with self.assertRaises(pb.Refusal) as caught:
                open_pr(root, forge)
            self.assertEqual(git(remote, "branch", "--list", "ci/ontology-pin-bump").strip(), "")
        self.assertEqual(caught.exception.files, [".github/workflows/ci.yml"])
        self.assertEqual(forge.writes(), [])


@RUNS_SCRIPTS
class PlantedGitHook(unittest.TestCase):
    def test_a_git_hook_planted_in_the_checkout_does_not_run_while_the_bump_is_staged(self) -> None:
        # #126/AC-5: defense in depth, the caller's script runs before the push credential exists (#148: git no longer commits or pushes)
        with component({}) as root:
            prepare_bumped(root)
            marker = root.parent / "hook-ran"
            for hook in ("pre-commit", "commit-msg", "pre-push", "post-commit"):
                path = root / ".git" / "hooks" / hook
                path.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
                path.chmod(0o755)
            open_pr(root, FakeForge())
            self.assertFalse(marker.exists())


def staged_tree(root: Path) -> str:
    """The tree `open-pr` would commit: the tracked changes plus the contract's index.json."""
    git(root, "add", "-u", "--", ".")
    git(root, "add", "--", ".ontology/index.json")
    return git(root, "write-tree").strip()


@contextlib.contextmanager
def fresh_clone(root: Path) -> Iterator[Path]:
    """What the second job has: a new checkout of the same commit, with none of the first job's changes."""
    with tempfile.TemporaryDirectory() as tmp:
        clone = Path(tmp) / "work"
        subprocess.run(["git", "clone", "-q", git(root, "remote", "get-url", "origin").strip(), str(clone)], check=True, capture_output=True)
        git(clone, "config", "user.name", "t")
        git(clone, "config", "user.email", "t@t")
        yield clone


SCRIPT_FILES = {
    "src/generated.txt": "before\n",
    "src/gone.txt": "bye\n",
    "src/crlf.txt": "one\r\ntwo\r\n",
    "src/blob.bin": "a\x00b\n",
    "tools/run.sh": "#!/bin/sh\n",
}


def run_caller_script(root: Path) -> None:
    """What a post-rewrite script of the caller does to the checkout."""
    (root / "src/generated.txt").write_text("after the script\n", encoding="utf-8")
    (root / "src/gone.txt").unlink()
    (root / "src/crlf.txt").write_text("one\r\ntwo changed\r\n", encoding="utf-8")
    (root / "src/blob.bin").write_text("a\x00c\n", encoding="utf-8")
    (root / "tools/run.sh").chmod(0o755)
    (root / "src/untracked.txt").write_text("new and never staged\n", encoding="utf-8")


def head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD").strip()


class PatchHandoff(unittest.TestCase):
    """The first job writes the diff of the tracked files; the second validates it and applies it to a fresh checkout."""

    def test_the_patch_rebuilds_in_a_fresh_checkout_the_tree_the_commit_would_hold(self) -> None:
        # #126/AC-3: line endings, a binary file, a removal and a mode change travel in the patch
        expected = [".ontology/index.json", ".ontology/version.yml", "src/blob.bin", "src/crlf.txt", "src/generated.txt", "src/gone.txt", "tools/run.sh"]
        with component(SCRIPT_FILES) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            run_caller_script(root)
            patch = Path(tmp) / "bump.patch"
            self.assertEqual(pb.make_patch(root, ".ontology", head(root), patch), expected)
            tree = staged_tree(root)
            with fresh_clone(root) as clone:
                self.assertEqual(pb.apply_patch(clone, ".ontology", patch), expected)
                self.assertEqual(staged_tree(clone), tree)
                self.assertFalse((clone / "src/untracked.txt").exists())

    def test_the_commit_and_the_pull_request_are_the_ones_the_single_job_opened(self) -> None:
        # #126/AC-1 and AC-3: same files, same title, same body
        single, split = FakeForge(), FakeForge()
        with component(SCRIPT_FILES) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            run_caller_script(root)
            patch = Path(tmp) / "bump.patch"
            pb.make_patch(root, ".ontology", head(root), patch)
            open_pr(root, single)
            remote = Path(git(root, "remote", "get-url", "origin").strip())
            tip = git(remote, "rev-parse", "ci/ontology-pin-bump")
            with fresh_clone(root) as clone:
                pb.apply_patch(clone, ".ontology", patch)
                open_pr(clone, split)
            self.assertEqual(git(remote, "rev-parse", "ci/ontology-pin-bump"), tip)  # the same tree: no new push (#126)
        self.assertEqual(single.pr_writes(), split.pr_writes())

    def test_a_patch_without_a_caller_script_holds_the_two_files_of_today(self) -> None:
        # #126/AC-1
        with component({"src/other.txt": "x\n"}) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            patch = Path(tmp) / "bump.patch"
            self.assertEqual(pb.make_patch(root, ".ontology", head(root), patch), [".ontology/index.json", ".ontology/version.yml"])

    def test_the_index_may_be_new_even_when_the_commit_does_not_track_it(self) -> None:
        # #126/AC-3: open-pr adds it by name, so the patch may create it
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            git(root, "rm", "-q", ".ontology/index.json")
            git(root, "commit", "-m", "untrack the index")
            git(root, "push", "origin", "main")
            prepare_bumped(root)
            patch = Path(tmp) / "bump.patch"
            self.assertEqual(pb.make_patch(root, ".ontology", head(root), patch), [".ontology/index.json", ".ontology/version.yml"])
            with fresh_clone(root) as clone:
                self.assertEqual(pb.apply_patch(clone, ".ontology", patch), [".ontology/index.json", ".ontology/version.yml"])
                self.assertEqual((clone / ".ontology/index.json").read_text(encoding="utf-8"), '{"version": "0.5.0"}\n')

    def test_a_workflow_file_is_refused_naming_it_by_the_first_job_and_again_by_the_second(self) -> None:
        # #126/AC-3 and AC-6: the app has no `workflows` permission
        with component({".github/workflows/ci.yml": "on: push\n"}) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            (root / ".github/workflows/ci.yml").write_text("on: pull_request\n", encoding="utf-8")
            patch = Path(tmp) / "bump.patch"
            with self.assertRaises(pb.Refusal) as first:
                pb.make_patch(root, ".ontology", head(root), patch)
            self.assertEqual(first.exception.files, [".github/workflows/ci.yml"])
            self.assertFalse(patch.exists())
            # a patch the first job did not write (an artifact is data of the caller's job) (#126)
            patch.write_text(git(root, "diff", "--binary", "--full-index", "HEAD"), encoding="utf-8")
            with fresh_clone(root) as clone, self.assertRaises(pb.Refusal) as second:
                pb.apply_patch(clone, ".ontology", patch)
            self.assertEqual(second.exception.files, [".github/workflows/ci.yml"])

    def test_a_file_the_commit_does_not_track_is_refused_even_when_the_script_staged_it(self) -> None:
        # #126/AC-3: the second job applies only changes to files tracked at the commit it checked out
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            (root / "src").mkdir()
            (root / "src/created.txt").write_text("staged by the script\n", encoding="utf-8")
            git(root, "add", "src/created.txt")
            patch = Path(tmp) / "bump.patch"
            pb.make_patch(root, ".ontology", head(root), patch)
            with fresh_clone(root) as clone:
                with self.assertRaises(pb.Refusal) as caught:
                    pb.apply_patch(clone, ".ontology", patch)
                self.assertEqual(caught.exception.files, ["src/created.txt"])
                self.assertEqual(git(clone, "status", "--porcelain"), "")

    def test_a_symlink_or_a_submodule_is_refused(self) -> None:
        # #126/AC-3: the tree the script left may hold anything; a link is not a text file of the caller
        for kind in ("symlink", "submodule", "symlink over a tracked file"):
            with self.subTest(kind=kind), component({"src/generated.txt": "before\n"}) as root, tempfile.TemporaryDirectory() as tmp:
                prepare_bumped(root)
                if kind == "symlink":
                    os.symlink("/etc/passwd", root / "src/link")
                    git(root, "add", "src/link")
                elif kind == "submodule":
                    (root / "deps/sub").mkdir(parents=True)  # a nested repository: `add -u` would drop a gitlink with no folder (#126)
                    git(root / "deps/sub", "init", "-q", "-b", "main")
                    git(root / "deps/sub", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
                    git(root, "add", "deps/sub")
                else:
                    (root / "src/generated.txt").unlink()
                    os.symlink("/etc/passwd", root / "src/generated.txt")
                patch = Path(tmp) / "bump.patch"
                pb.make_patch(root, ".ontology", head(root), patch)
                with fresh_clone(root) as clone, self.assertRaises(pb.Refusal):
                    pb.apply_patch(clone, ".ontology", patch)

    def test_a_patch_aimed_outside_the_checkout_or_into_git_is_refused_and_nothing_is_written(self) -> None:
        # #126/AC-5: the artifact is data of a job that ran the caller's code
        header = "new file mode 100644\nindex 0000000..e69de29\n--- /dev/null\n+++ b/{0}\n@@ -0,0 +1 @@\n+x\n"
        crafted = {
            "parent": f"diff --git a/../evil.txt b/../evil.txt\n{header.format('../evil.txt')}",
            "git dir": f"diff --git a/.git/hooks/pre-commit b/.git/hooks/pre-commit\n{header.format('.git/hooks/pre-commit')}",
            "absolute": f"diff --git a//tmp/evil.txt b//tmp/evil.txt\n{header.format('/tmp/evil.txt')}",
        }
        for label, text in crafted.items():
            with self.subTest(patch=label), component({}) as root, fresh_clone(root) as clone, tempfile.TemporaryDirectory() as tmp:
                patch = Path(tmp) / "bump.patch"
                patch.write_text(text, encoding="utf-8")
                with self.assertRaises((pb.Refusal, oc.InputError)):
                    pb.apply_patch(clone, ".ontology", patch)
                self.assertFalse((clone.parent / "evil.txt").exists())
                self.assertFalse((clone / ".git/hooks/pre-commit").exists())
                self.assertEqual(git(clone, "status", "--porcelain"), "")

    def test_a_rename_is_judged_by_both_of_its_paths(self) -> None:
        # #126/AC-3: a rename into .github/workflows/ must not slip past a check on one path only
        text = "diff --git a/.ontology/version.yml b/.github/workflows/x.yml\nsimilarity index 100%\nrename from .ontology/version.yml\nrename to .github/workflows/x.yml\n"
        with component({}) as root, fresh_clone(root) as clone, tempfile.TemporaryDirectory() as tmp:
            patch = Path(tmp) / "bump.patch"
            patch.write_text(text, encoding="utf-8")
            with self.assertRaises(pb.Refusal) as caught:
                pb.apply_patch(clone, ".ontology", patch)
            self.assertIn(".github/workflows/x.yml", caught.exception.files)
            self.assertEqual(git(clone, "status", "--porcelain"), "")

    def assert_refused_and_untouched(self, clone: Path, patch: Path, text: str) -> None:
        before = git(clone, "status", "--porcelain")
        patch.write_text(text, encoding="utf-8")
        with self.assertRaises(oc.InputError):
            pb.apply_patch(clone, ".ontology", patch)
        self.assertEqual(git(clone, "status", "--porcelain"), before)

    def test_an_empty_garbage_or_stale_patch_is_refused_and_leaves_the_tree_alone(self) -> None:
        # #126/AC-3
        with component(SCRIPT_FILES) as root, tempfile.TemporaryDirectory() as tmp, fresh_clone(root) as clone:
            prepare_bumped(root)
            run_caller_script(root)
            good = Path(tmp) / "good.patch"
            pb.make_patch(root, ".ontology", head(root), good)
            (clone / "src/generated.txt").write_text("diverged\n", encoding="utf-8")
            for label, text in {"empty": "", "garbage": "not a patch\n", "stale": good.read_text(encoding="utf-8")}.items():
                with self.subTest(patch=label):
                    self.assert_refused_and_untouched(clone, Path(tmp) / f"{label}.patch", text)
            self.assertEqual((clone / "src/gone.txt").read_text(encoding="utf-8"), "bye\n")

    def test_a_script_that_committed_or_left_the_commit_is_refused(self) -> None:
        # #126/AC-2: the pull request is built on the commit the run checked out
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            base = head(root)
            git(root, "commit", "-a", "-m", "committed by the script")
            with self.assertRaises(oc.InputError):
                pb.make_patch(root, ".ontology", base, Path(tmp) / "bump.patch")

    def test_a_refused_name_with_a_line_break_cannot_start_another_workflow_command(self) -> None:
        # #126/AC-5: the names come from a patch of a job that ran the caller's code, and the refusal is printed to the log
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            (root / "evil\n::stop-commands::x").write_text("x\n", encoding="utf-8")
            git(root, "add", "-A", "--", "evil*")
            patch = Path(tmp) / "bump.patch"
            pb.make_patch(root, ".ontology", head(root), patch)
            err = io.StringIO()
            with fresh_clone(root) as clone, contextlib.redirect_stderr(err):
                self.assertEqual(pb.main(["apply-patch", "--root", str(clone), "--path", ".ontology", "--patch", str(patch)], env={}), 1)
        self.assertEqual(len(err.getvalue().splitlines()), 1)
        self.assertIn("evil", err.getvalue())

    def test_the_commands_exit_0_on_a_clean_patch_1_on_a_refusal_and_2_on_a_bad_input(self) -> None:
        # #126/AC-3 and AC-5
        with component({".github/workflows/ci.yml": "on: push\n"}) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            patch = Path(tmp) / "bump.patch"
            out, err = io.StringIO(), io.StringIO()
            args = ["--root", str(root), "--path", "./.ontology/"]
            with contextlib.redirect_stdout(out):
                self.assertEqual(pb.main(["make-patch", *args, "--base", head(root), "--output", str(patch)], env={}), 0)
            self.assertIn(".ontology/version.yml", out.getvalue())
            with fresh_clone(root) as clone, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(pb.main(["apply-patch", "--root", str(clone), "--path", ".ontology", "--patch", str(patch)], env={}), 0)
            (root / ".github/workflows/ci.yml").write_text("on: pull_request\n", encoding="utf-8")
            with contextlib.redirect_stderr(err):
                self.assertEqual(pb.main(["make-patch", *args, "--base", head(root), "--output", str(Path(tmp) / "x.patch")], env={}), 1)
            self.assertIn(".github/workflows/ci.yml", err.getvalue())
            with fresh_clone(root) as clone, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pb.main(["apply-patch", "--root", str(clone), "--path", ".ontology", "--patch", str(Path(tmp) / "missing.patch")], env={}), 2)
                self.assertEqual(pb.main(["apply-patch", "--root", str(clone), "--path", "../x", "--patch", str(patch)], env={}), 2)


class PostRewriteScriptPath(unittest.TestCase):
    def test_a_tracked_executable_regular_file_is_accepted_and_returned_normalized(self) -> None:
        # #126/AC-4
        with component({}) as root:
            add_file(root, "tools/post.sh")
            for value in ("tools/post.sh", "./tools/post.sh", "tools//post.sh", "tools/./post.sh"):
                with self.subTest(script=value):
                    self.assertEqual(pb.check_hook_script(root, value), "tools/post.sh")

    def test_an_absolute_path_or_one_with_a_parent_segment_is_refused(self) -> None:
        # #126/AC-4
        with component({}) as root:
            add_file(root, "tools/post.sh")
            for value in ("", "/etc/passwd", f"{root}/tools/post.sh", "../x", "tools/../tools/post.sh", "tools/.."):
                with self.subTest(script=value), self.assertRaises(oc.InputError):
                    pb.check_hook_script(root, value)

    def test_a_path_that_is_not_a_tracked_regular_executable_file_is_refused(self) -> None:
        # #126/AC-4: missing, untracked, a directory, a symlink, a submodule, not executable
        with component({"tools/readme.md": "x\n"}) as root:
            add_file(root, "tools/plain.sh", executable=False)
            (root / "tools/untracked.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            (root / "tools/untracked.sh").chmod(0o755)
            os.symlink("plain.sh", root / "tools/link.sh")
            git(root, "add", "tools/link.sh")
            git(root, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},tools/sub")
            git(root, "commit", "-m", "link and submodule")
            for value in ("tools/missing.sh", "tools/untracked.sh", "tools", "tools/link.sh", "tools/sub", "tools/plain.sh", "tools/*.sh", "tools/p?ain.sh"):
                with self.subTest(script=value), self.assertRaises(oc.InputError):
                    pb.check_hook_script(root, value)

    def test_a_tracked_executable_that_is_a_symlink_in_the_working_tree_is_refused(self) -> None:
        # #126/AC-4: the index says 100755, the tree holds something else
        with component({}) as root:
            add_file(root, "tools/post.sh")
            (root / "tools/post.sh").unlink()
            os.symlink("/bin/true", root / "tools/post.sh")
            with self.assertRaises(oc.InputError):
                pb.check_hook_script(root, "tools/post.sh")

    def test_a_checkout_without_git_is_refused(self) -> None:
        # #126/AC-4
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(oc.InputError):
            pb.check_hook_script(Path(tmp), "tools/post.sh")

    def test_the_command_exits_2_on_a_bad_path_and_prints_the_good_one(self) -> None:
        # #126/AC-4
        with component({}) as root:
            add_file(root, "tools/post.sh")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(pb.main(["check-hook", "--root", str(root), "--script", "./tools/post.sh"], env={}), 0)
            self.assertEqual(out.getvalue(), "tools/post.sh\n")
            with contextlib.redirect_stderr(err):
                self.assertEqual(pb.main(["check-hook", "--root", str(root), "--script", "../tools/post.sh"], env={}), 2)
            self.assertIn("::error::", err.getvalue())


@contextlib.contextmanager
def hook_workspace() -> Iterator[Path]:
    """A caller checkout with the scripts of this repository beside it, as the workflow's second checkout leaves them."""
    with component({}) as root:
        scripts = root / ".ontology-pin-bump/.github/scripts"
        scripts.mkdir(parents=True)
        for module in ("ontology_pin_bump.py", "ontology_conformance.py", "ontology_wheels.py"):
            shutil.copy(HERE / module, scripts / module)
        yield root


@contextlib.contextmanager
def hook_workspace_with(body: str) -> Iterator[Path]:
    """The same, with `tools/post.sh` tracked and executable."""
    with hook_workspace() as root:
        add_file(root, "tools/post.sh", body)
        yield root


def run_step(name: str, root: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    """The `run:` of a step, as the runner's `bash -e` runs it, with the env the step declares (from a foreign cwd)."""
    tmp = root.parent
    for folder in ("home", "temp"):
        (tmp / folder).mkdir(exist_ok=True)
    for file in ("github-env", "github-path"):
        (tmp / file).write_text("", encoding="utf-8")
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp / "home"),
        "GITHUB_WORKSPACE": str(root),
        "RUNNER_TEMP": str(tmp / "temp"),
        "GITHUB_ENV": str(tmp / "github-env"),
        "GITHUB_PATH": str(tmp / "github-path"),
        **extra,
    }
    return subprocess.run(["bash", "-e", "-c", run_block(step_text(name))], cwd=tmp, env=env, capture_output=True, text=True)


def run_hook_step(root: Path, script: str = "tools/post.sh") -> subprocess.CompletedProcess[str]:
    return run_step(
        HOOK_STEP,
        root,
        POST_REWRITE_SCRIPT=script,
        ONTOLOGY_VERSION="0.5.0",
        ONTOLOGY_IMAGE=NEW_IMAGE,
        ONTOLOGY_WHEELS_DIR=str(root.parent / "temp" / "wheels"),
    )


def fake_gh(tmp: Path, answer: str | None) -> None:
    """A `gh` on the PATH that logs its arguments and whether GH_TOKEN reached it, and answers like `--jq .default_branch`.

    `answer` is the branch it prints; None makes it fail with a message that must never reach the step's output."""
    (tmp / "bin").mkdir(exist_ok=True)
    body = "exit 1" if answer is None else f"printf '%s\\n' {shlex.quote(answer)}"
    (tmp / "bin/gh").write_text(
        "#!/bin/sh\n"
        f'printf \'%s\\n\' "$@" > {shlex.quote(str(tmp / "gh-args.txt"))}\n'
        f'printf \'%s\' "${{GH_TOKEN:+set}}" > {shlex.quote(str(tmp / "gh-token.txt"))}\n'
        'echo "gh-failure-text-must-not-leak" >&2\n'
        f"{body}\n",
        encoding="utf-8",
    )
    (tmp / "bin/gh").chmod(0o755)


def run_validate_step(
    root: Path, script: str = "tools/post.sh", ref: str = "refs/heads/main", default_branch: str | None = "main"
) -> subprocess.CompletedProcess[str]:
    """The step with the default branch as the REST API answers it (None: the lookup fails). The payload carries no repository, as on `schedule`."""
    fake_gh(root.parent, default_branch)
    return run_step(
        VALIDATE_STEP,
        root,
        PATH=f"{root.parent / 'bin'}{os.pathsep}{os.environ['PATH']}",
        GH_TOKEN="fake-token-value",
        GITHUB_REPOSITORY="barte-ai-services/caller",
        POST_REWRITE_SCRIPT=script,
        CALLER_REF=ref,
    )


DUMP = '#!/bin/sh\n{ pwd; printf "%s\\n" "$ONTOLOGY_VERSION" "$ONTOLOGY_IMAGE" "$ONTOLOGY_WHEELS_DIR"; env; } > "$PWD/hook-out.txt"\n'


@RUNS_SCRIPTS
class HookStep(unittest.TestCase):
    """The hook step's `run:` executed for real: the script runs at the checkout root with the three values and no token."""

    def test_the_script_runs_at_the_checkout_root_with_the_version_the_image_and_the_wheels_dir(self) -> None:
        # #126/AC-2
        with hook_workspace_with(DUMP + "echo changed >> .ontology/version.yml\n") as root:
            result = run_hook_step(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = (root / "hook-out.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(Path(lines[0]).resolve(), root.resolve())
            self.assertEqual(lines[1:4], ["0.5.0", NEW_IMAGE, str(root.parent / "temp" / "wheels")])
            self.assertIn("changed", (root / ".ontology/version.yml").read_text(encoding="utf-8"))

    def test_the_script_environment_carries_no_token_and_no_key(self) -> None:
        # #126/AC-5
        with hook_workspace_with(DUMP) as root:
            self.assertEqual(run_hook_step(root).returncode, 0)
            keys = {line.split("=", 1)[0] for line in (root / "hook-out.txt").read_text(encoding="utf-8").splitlines() if "=" in line}
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "REGISTRY_TOKEN", "APP_SLUG"} & keys)
        self.assertFalse([key for key in keys if "TOKEN" in key or "PRIVATE_KEY" in key or "SECRET" in key])

    def test_a_bad_path_fails_before_the_script_runs(self) -> None:
        # #126/AC-4: untracked, absolute, with `..`, a directory: nothing of the caller's runs
        with hook_workspace() as root:
            (root / "tools").mkdir()
            (root / "tools/post.sh").write_text("#!/bin/sh\ntouch ran\n", encoding="utf-8")
            (root / "tools/post.sh").chmod(0o755)
            for value in ("tools/post.sh", "/bin/true", "../x", "tools"):
                with self.subTest(script=value):
                    self.assertNotEqual(run_hook_step(root, value).returncode, 0)
                    self.assertFalse((root / "ran").exists())

    def test_a_script_that_exits_non_zero_fails_the_step(self) -> None:
        # #126/AC-2: no PR then
        with hook_workspace_with("#!/bin/sh\nexit 3\n") as root:
            self.assertNotEqual(run_hook_step(root).returncode, 0)

    def test_a_script_that_only_changes_tracked_files_and_adds_files_passes(self) -> None:
        # #126/AC-3
        with hook_workspace_with('#!/bin/sh\necho x > new.txt\necho y >> .ontology/index.json\n') as root:
            result = run_hook_step(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("M .ontology/index.json", git(root, "status", "--porcelain"))


@RUNS_SCRIPTS
class ValidateStep(unittest.TestCase):
    """The validate step's `run:` executed for real: the script is checked, and with it the branch the run is on."""

    def test_a_run_on_the_default_branch_passes(self) -> None:
        # #126/AC-4
        with hook_workspace_with("#!/bin/sh\ntouch ran\n") as root:
            result = run_validate_step(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((root / "ran").exists())  # the step checks the script, it does not run it (#126)

    def test_a_run_on_any_other_ref_is_refused_before_the_script_is_looked_at(self) -> None:
        # #126/AC-5: the script is code of the caller's default branch; a branch, a tag or a pull request ref is not
        with hook_workspace_with("#!/bin/sh\nexit 0\n") as root:
            for ref in ("refs/heads/feature", "refs/heads/main2", "refs/heads/mai", "refs/tags/main", "refs/pull/7/merge", "main", ""):
                with self.subTest(ref=ref):
                    result = run_validate_step(root, ref=ref)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("::error::", result.stdout + result.stderr)

    def test_the_default_branch_is_read_from_the_api_with_the_job_token(self) -> None:
        # #126/AC-5: the payload of a `schedule` run has no repository, so the branch comes from REST, read-only
        with hook_workspace_with("#!/bin/sh\nexit 0\n") as root:
            result = run_validate_step(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root.parent / "gh-args.txt").read_text(encoding="utf-8").split(), ["api", "repos/barte-ai-services/caller", "--jq", ".default_branch"])
            self.assertEqual((root.parent / "gh-token.txt").read_text(encoding="utf-8"), "set")

    def test_a_scheduled_run_on_the_default_branch_passes_without_any_repository_payload(self) -> None:
        # #126/AC-5: no DEFAULT_BRANCH in the environment at all; the API answers `main`
        with hook_workspace_with("#!/bin/sh\nexit 0\n") as root:
            result = run_validate_step(root, ref="refs/heads/main", default_branch="main")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("DEFAULT_BRANCH", step_text(VALIDATE_STEP))

    def test_a_default_branch_that_is_not_main_is_honoured(self) -> None:
        # #126/AC-5
        with hook_workspace_with("#!/bin/sh\nexit 0\n") as root:
            self.assertEqual(run_validate_step(root, ref="refs/heads/trunk", default_branch="trunk").returncode, 0)
            self.assertNotEqual(run_validate_step(root, ref="refs/heads/main", default_branch="trunk").returncode, 0)

    def test_an_unknown_default_branch_fails_closed(self) -> None:
        # #126/AC-5: an empty answer from the API, or a lookup that fails, refuses every ref, and names neither the ref nor the failure
        with hook_workspace_with("#!/bin/sh\nexit 0\n") as root:
            for answer, ref in itertools.product(("", None), ("refs/heads/", "refs/heads/main", "")):
                with self.subTest(answer=answer, ref=ref):
                    result = run_validate_step(root, ref=ref, default_branch=answer)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("::error::", result.stdout + result.stderr)
                    self.assertNotIn("gh-failure-text-must-not-leak", result.stdout + result.stderr)
            result = run_validate_step(root, ref="refs/heads/secret-name", default_branch=None)
            self.assertNotIn("secret-name", result.stdout + result.stderr)

    def test_the_ref_and_the_default_branch_are_data_never_shell(self) -> None:
        # #126/AC-5: a branch name is an attacker-chosen string
        with hook_workspace_with("#!/bin/sh\nexit 0\n") as root:
            name = "x;touch pwned;$(touch pwned)"
            self.assertEqual(run_validate_step(root, ref=f"refs/heads/{name}", default_branch=name).returncode, 0)
            self.assertNotEqual(run_validate_step(root, ref="refs/heads/x", default_branch=name).returncode, 0)
            self.assertFalse((root / "pwned").exists())
            self.assertFalse((root.parent / "pwned").exists())

    def test_a_bad_script_path_is_still_refused_on_the_default_branch(self) -> None:
        # #126/AC-4
        with hook_workspace() as root:
            for value in ("tools/missing.sh", "/bin/true", "../x"):
                with self.subTest(script=value):
                    self.assertNotEqual(run_validate_step(root, value).returncode, 0)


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
        # #91/AC-6 and #126/AC-5: the workflow and the first job read contents and packages; the second job reads contents only
        blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .+\n)+)", WORKFLOW)
        self.assertEqual(len(blocks), 3)
        for _, body in blocks:
            self.assertLessEqual({line.strip() for line in body.strip().splitlines()}, {"contents: read", "packages: read"})
        self.assertEqual(sorted(line.strip() for line in blocks[0][1].strip().splitlines()), ["contents: read", "packages: read"])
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
        step = WORKFLOW.split("GH_TOKEN: ${{ steps.app.outputs.token }}", 1)[0].rsplit("- name:", 1)[1]
        self.assertIn("Open or update the pull request", step)

    def test_every_checkout_drops_the_credentials(self) -> None:
        # #126/AC-5: two checkouts in each of the two jobs
        checkouts = [step for step in re.split(r"(?m)^\s+- ", WORKFLOW) if "actions/checkout@" in step]
        self.assertEqual(len(checkouts), 4)
        for step in checkouts:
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
                    # #126: `if:` may compare the optional input with '' (it never reaches a shell); everything else is an env value
                    self.assertRegex(line, rf"^\s+(?:[A-Z_]+|repositories|ref): \$\{{\{{ |^\s+if: .*inputs\.{INPUT} != ''$")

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
        self.assertIn("ontology_wheels_test.py", SCRIPTS_TEST)  # #129
        self.assertIn(".github/workflows/ontology-pin-bump.yml", SCRIPTS_TEST)
        self.assertIn("docs/ontology-pin-bump.md", SCRIPTS_TEST)
    def test_the_new_input_is_an_optional_string_that_defaults_to_empty(self) -> None:
        # #126/AC-1
        self.assertRegex(WORKFLOW, rf'(?s)      {INPUT}:\n(?:        [^\n]*\n)*?        type: string\n(?:        [^\n]*\n)*?        default: ""')
        self.assertNotRegex(WORKFLOW, rf"(?s)      {INPUT}:\n(?:        [^\n]*\n)*?        required: true")

    def test_the_new_steps_run_only_when_the_input_is_set_and_the_hook_only_with_a_bump(self) -> None:
        # #126/AC-1: without the input no new step runs
        self.assertIn(f"        if: inputs.{INPUT} != ''\n", step_text(VALIDATE_STEP))
        self.assertIn(f"        if: steps.bump.outputs.bump == 'true' && inputs.{INPUT} != ''\n", step_text(HOOK_STEP))
        index = step_text("Generate the index from the new image")
        self.assertIn("if: steps.bump.outputs.bump == 'true'\n", index)

    def test_the_first_job_validates_rewrites_runs_the_script_then_hands_over_the_patch(self) -> None:
        # #126/AC-1, AC-2 and AC-3: validate before the rewrite, the script after the index, the patch after the script
        self.assertEqual(
            step_names(REWRITE_JOB),
            [
                "Checkout the caller",
                "Checkout this workflow's scripts at its own commit",
                VALIDATE_STEP,
                "Compare the pin with the latest published version and rewrite it",
                "Log in to ghcr",
                "Generate the index from the new image",
                SWAP_STEP,
                UV_STEP,
                LOCK_STEP,
                HOOK_STEP,
                PATCH_STEP,
                UPLOAD_STEP,
            ],
        )

    def test_the_second_job_checks_out_validates_and_applies_the_patch_before_the_app_token(self) -> None:
        # #126/AC-3 and AC-5
        self.assertEqual(
            step_names(OPEN_PR_JOB),
            [
                "Checkout the caller at the commit that started the run",
                "Checkout this workflow's scripts at its own commit",
                DOWNLOAD_STEP,
                APPLY_STEP,
                APP_STEP,
                OPEN_PR_STEP,
            ],
        )

    def test_the_hook_step_receives_the_version_the_image_and_the_wheels_dir_and_nothing_else(self) -> None:
        # #126/AC-2 and AC-5
        self.assertEqual(
            step_env(step_text(HOOK_STEP)),
            {
                "POST_REWRITE_SCRIPT": f"${{{{ inputs.{INPUT} }}}}",
                "ONTOLOGY_VERSION": "${{ steps.bump.outputs.version }}",
                "ONTOLOGY_IMAGE": "${{ steps.bump.outputs.image }}",
                "ONTOLOGY_WHEELS_DIR": "${{ runner.temp }}/wheels",
            },
        )
        self.assertEqual(
            step_env(step_text(VALIDATE_STEP)),
            {
                "POST_REWRITE_SCRIPT": f"${{{{ inputs.{INPUT} }}}}",
                "CALLER_REF": "${{ github.ref }}",
                "GH_TOKEN": "${{ github.token }}",
            },
        )

    def test_the_hook_step_holds_no_token_no_secret_and_no_app_output(self) -> None:
        # #126/AC-5: the validate step holds the read-only job token to ask the API for the default branch, in its env only
        for name in (VALIDATE_STEP, HOOK_STEP):
            step = step_text(name)
            with self.subTest(step=name):
                for text in ("secrets.", "steps.app", "REGISTRY_TOKEN", "GITHUB_TOKEN", "app-private-key", "APP_SLUG"):
                    self.assertNotIn(text, step)
                self.assertNotIn("${{", run_block(step))
                self.assertNotIn("uses:", step)
        hook = step_text(HOOK_STEP)
        for text in ("github.token", "GH_TOKEN"):
            self.assertNotIn(text, hook)
        self.assertNotIn("GH_TOKEN", run_block(step_text(VALIDATE_STEP)).replace("unset GH_TOKEN", ""))  # #126/AC-5: no value of it is written in the run

    def test_the_workflow_gains_no_secret_and_no_permission(self) -> None:
        # #126/AC-5
        self.assertEqual(re.findall(r"(?m)^      ([\w-]+):\n        description: \"The private key", WORKFLOW), ["app-private-key"])
        code = "\n".join(line for line in WORKFLOW.splitlines() if not line.lstrip().startswith("#"))
        self.assertEqual(code.count("${{ secrets."), 1)
        self.assertEqual(code.count("permission-"), 2)  # #126: the app token's contents and pull-requests, as before
        self.assertEqual(len(re.findall(r"(?m)^ *permissions:", code)), 3)  # the workflow, and one block for each of the two jobs (#126)
        self.assertEqual(code.count("vars."), 1)

    def test_the_secret_the_app_and_its_token_exist_only_in_the_job_that_runs_no_code_of_the_caller(self) -> None:
        # #126/AC-5: the app key never shares a job (a runner) with the caller's script
        rewrite = job_text(REWRITE_JOB)
        for text in ("secrets.", "secrets[", "app-private-key", "create-github-app-token", "ARGOS_APP_ID", "steps.app", "APP_SLUG", "inherit"):
            with self.subTest(text=text):
                self.assertNotIn(text, rewrite)
        # #126/AC-5: the one GH_TOKEN of this job is the read-only job token of the validate step, never the app's
        self.assertEqual(re.findall(r"GH_TOKEN: .*", rewrite), ["GH_TOKEN: ${{ github.token }}"])
        self.assertIn("GH_TOKEN: ${{ github.token }}", step_text(VALIDATE_STEP))
        second = job_text(OPEN_PR_JOB)
        self.assertEqual(second.count("${{ secrets."), 1)
        self.assertIn("private-key: ${{ secrets.app-private-key }}", second)
        self.assertEqual(second.count("steps.app.outputs.token"), 1)
        self.assertIn("app-id: ${{ vars.ARGOS_APP_ID }}", second)

    def test_the_job_that_runs_the_script_reads_only_and_the_one_that_opens_the_pr_reads_contents(self) -> None:
        # #126/AC-5
        def permissions(job: str) -> list[str]:
            block = re.search(r"(?m)^    permissions:\n((?:      .+\n)+)", job_text(job))
            self.assertIsNotNone(block, job)
            return sorted(line.strip() for line in block.group(1).splitlines()) if block else []

        self.assertEqual(permissions(REWRITE_JOB), ["contents: read", "packages: read"])
        self.assertEqual(permissions(OPEN_PR_JOB), ["contents: read"])

    def test_it_is_two_jobs_and_the_second_runs_after_the_first_and_only_on_a_bump(self) -> None:
        # #126/AC-1 and AC-5
        self.assertEqual(list(jobs()), [REWRITE_JOB, OPEN_PR_JOB])
        self.assertIn(f"    needs: {REWRITE_JOB}\n", job_text(OPEN_PR_JOB))
        self.assertIn(f"    if: needs.{REWRITE_JOB}.outputs.bump == 'true'\n", job_text(OPEN_PR_JOB))
        outputs = re.search(r"(?m)^    outputs:\n((?:      .+\n)+)", job_text(REWRITE_JOB))
        self.assertIsNotNone(outputs)
        # data only, taken from the step that ran before the caller's script (#126)
        self.assertEqual(outputs.group(1).splitlines() if outputs else [], ["      bump: ${{ steps.bump.outputs.bump }}"])

    def test_the_second_job_runs_no_code_of_the_caller(self) -> None:
        # #126/AC-5: nothing of the caller's runs where the app key is; only this repository's scripts, isolated
        second = job_text(OPEN_PR_JOB)
        for text in (INPUT, "POST_REWRITE_SCRIPT", "check-hook", "./$script", "docker", "exclude", "REGISTRY_TOKEN", "steps.bump"):
            with self.subTest(text=text):
                self.assertNotIn(text, second)
        calls = re.findall(r"python3 [^\n]*", second)
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertRegex(call, r'^python3 -E -s "\$GITHUB_WORKSPACE/\.ontology-pin-bump/\.github/scripts/ontology_pin_bump\.py" (apply-patch|open-pr)\b')
        self.assertEqual(len(re.findall(r"(?m)^\s+run:", second)), 2)  # no other shell (#126)
        self.assertIn("ref: ${{ github.sha }}", step_text("Checkout the caller at the commit that started the run"))

    def test_the_patch_is_written_after_the_script_and_travels_by_a_one_day_artifact(self) -> None:
        # #126/AC-3: job 1 uploads, job 2 downloads and applies, same name; both actions pinned by SHA
        patch, upload, download = step_text(PATCH_STEP), step_text(UPLOAD_STEP), step_text(DOWNLOAD_STEP)
        self.assertIn("if: steps.bump.outputs.bump == 'true'\n", patch)
        self.assertIn("if: steps.bump.outputs.bump == 'true'\n", upload)
        self.assertEqual(step_env(patch), {"CONTRACT_PATH": "${{ inputs.path }}", "BASE_SHA": "${{ github.sha }}"})
        self.assertRegex(run_block(patch), r'python3 -E -s "\$GITHUB_WORKSPACE/\.ontology-pin-bump/\.github/scripts/ontology_pin_bump\.py" make-patch')
        self.assertIn(f"uses: {UPLOAD_ACTION}\n", upload)
        self.assertIn(f"uses: {DOWNLOAD_ACTION}\n", download)
        self.assertIn(f"name: {ARTIFACT}\n", upload)
        self.assertIn(f"name: {ARTIFACT}\n", download)
        self.assertIn("retention-days: 1\n", upload)
        self.assertIn("if-no-files-found: error\n", upload)
        self.assertEqual(WORKFLOW.count("actions/upload-artifact@"), 1)
        self.assertEqual(WORKFLOW.count("actions/download-artifact@"), 1)
        self.assertIn(UPLOAD_STEP, job_text(REWRITE_JOB))
        self.assertIn(DOWNLOAD_STEP, job_text(OPEN_PR_JOB))

    def test_the_second_job_validates_the_patch_before_the_app_token_exists(self) -> None:
        # #126/AC-3 and AC-5
        second = job_text(OPEN_PR_JOB)
        order = [second.index(text) for text in ("download-artifact@", 'ontology_pin_bump.py" apply-patch', "create-github-app-token@", 'ontology_pin_bump.py" open-pr')]
        self.assertEqual(order, sorted(order))
        apply_step = step_text(APPLY_STEP)
        self.assertEqual(step_env(apply_step), {"CONTRACT_PATH": "${{ inputs.path }}"})
        self.assertNotIn("${{", run_block(apply_step))
        self.assertNotIn("if:", apply_step)  # a refusal is a failure, never a skipped step (#126)

    def test_the_default_branch_check_takes_the_ref_and_the_default_branch_from_env_only(self) -> None:
        # #126/AC-5: `github.ref` is a name the caller's contributors choose
        code = "\n".join(line for line in WORKFLOW.splitlines() if not line.lstrip().startswith("#"))
        self.assertEqual(len(re.findall(r"github\.ref\b", code)), 1)
        self.assertRegex(WORKFLOW, r"(?m)^          CALLER_REF: \$\{\{ github\.ref \}\}$")
        self.assertNotIn("${{", run_block(step_text(VALIDATE_STEP)))

    def test_the_registry_session_is_closed_before_the_hook_runs_and_the_wheels_are_copied_before_that(self) -> None:
        # #126/AC-2 and AC-5: the trap of the index step logs out when the step ends, the hook is a later step
        index = step_text("Generate the index from the new image")
        self.assertLess(index.index("trap '"), index.index("docker create"))
        self.assertRegex(index, r"trap '[^']*docker rm[^']*; docker logout ghcr\.io[^']*' EXIT")
        self.assertLess(index.index('docker cp "$container:/ontology"'), index.index('docker cp "$container:/wheels"'))
        self.assertLess(WORKFLOW.index("docker logout"), WORKFLOW.index(HOOK_STEP))

    def test_the_hook_is_run_from_the_validated_path_and_the_second_job_runs_python_isolated(self) -> None:
        # #126/AC-4 and AC-5
        block = run_block(step_text(HOOK_STEP))
        self.assertLess(block.index("check-hook"), block.index('"./$script"'))
        self.assertRegex(step_text(OPEN_PR_STEP), r'python3 -E -s "\$GITHUB_WORKSPACE/\.ontology-pin-bump/\.github/scripts/ontology_pin_bump\.py" open-pr')

    def test_the_open_pr_step_needs_nothing_new_to_publish_through_the_api(self) -> None:
        # #148/AC-5: the callers repin and nothing else changes; the git data API takes the contents: write the app already has
        self.assertEqual(set(step_env(step_text(OPEN_PR_STEP))), {"CONTRACT_PATH", "REPOSITORY", "APP_SLUG", "GH_TOKEN"})
        self.assertIn("permission-contents: write", step_text(APP_STEP))
        self.assertNotIn("permission-workflows", WORKFLOW)

    def test_the_header_and_the_doc_say_the_commit_is_published_through_the_api_and_signed(self) -> None:
        # #148/AC-1
        header = WORKFLOW.split("\non:\n", 1)[0]
        for text in ("git data API", "signs it", "never fetches, commits or pushes"):
            with self.subTest(text=text):
                self.assertIn(text, header)
        for text in ("pela API do GitHub", "Verified", "verification.verified: true", "compare-and-swap"):
            with self.subTest(text=text):
                self.assertIn(text, DOC)
        for text in ("push forçado", "--force-with-lease", "o do push"):
            with self.subTest(absent=text):
                self.assertNotIn(text, DOC)

    def test_the_header_describes_the_two_jobs_and_what_the_script_still_has(self) -> None:
        # #126/AC-5 and AC-6: the claim that the script receives no token was true of a step, not of a job
        header = WORKFLOW.split("\non:\n", 1)[0]
        for text in ("two jobs", REWRITE_JOB, OPEN_PR_JOB, "holds no secret", "read-only github.token", "artifact", "never runs code of the caller", "default branch"):
            with self.subTest(text=text):
                self.assertIn(text, header)
        for text in ("receives no token", "is not contained", "before the app token"):
            with self.subTest(absent=text):
                self.assertNotIn(text, header)

    def test_the_header_documents_the_input_what_the_script_receives_and_its_limits(self) -> None:
        # #126/AC-6
        header = WORKFLOW.split("\non:\n", 1)[0]
        for text in (INPUT, "ONTOLOGY_VERSION", "ONTOLOGY_IMAGE", "ONTOLOGY_WHEELS_DIR", "100755", ".github/workflows/", "untracked", "must not commit"):
            with self.subTest(text=text):
                self.assertIn(text, header)


# --- #129: the wheel, the lock and every mention of the old version -----------------------------------------------

OLD_VERSION, NEW_VERSION = "0.4.0", "0.5.0"
OLD_WHEEL = f"platform_ontology-{OLD_VERSION}-py3-none-any.whl"
NEW_WHEEL = f"platform_ontology-{NEW_VERSION}-py3-none-any.whl"
UV = shutil.which("uv")
REQUIRE_UV = os.environ.get("ONTOLOGY_PIN_BUMP_REQUIRE_UV") == "1"
UV_ENV = {**os.environ, "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never"}
SWAP_STEP = "Replace the wheel the caller carries"
UV_STEP = "Install uv"
LOCK_STEP = "Regenerate the uv lock"
UV_VERSION_PIN = "0.12.17"
SETUP_UV = "astral-sh/setup-uv@1c37ad07a6a961277cf70c0d37d6f313000f5884 # v10.3.0"


TestMethod = TypeVar("TestMethod", bound=Callable[..., None])


def needs_uv(test: TestMethod) -> TestMethod:
    """The tests that run the real uv are skipped where it is absent, unless the pipeline says it must be there."""
    if UV is not None:
        return test
    if not REQUIRE_UV:
        return unittest.skip("uv is not installed")(test)

    def missing(*_: object) -> None:
        raise AssertionError("ONTOLOGY_PIN_BUMP_REQUIRE_UV is set and uv is not on the PATH")

    return cast(TestMethod, missing)


def make_wheel(version: str) -> bytes:
    """A wheel `uv` can read: for the lock only its metadata counts."""
    dist = f"platform_ontology-{version}.dist-info"
    members = {
        "platform_ontology/__init__.py": "",
        f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: platform-ontology\nVersion: {version}\n",
        f"{dist}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{dist}/RECORD": "",
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in members.items():
            archive.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), text)
    return buffer.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def image_wheels(tmp: Path, version: str = NEW_VERSION) -> Path:
    """The /wheels of the new image, copied to the runner."""
    wheels = tmp / "image-wheels"
    wheels.mkdir()
    (wheels / f"platform_ontology-{version}-py3-none-any.whl").write_bytes(make_wheel(version))
    (wheels / "requirements.txt").write_text("", encoding="utf-8")
    return wheels


def commit_files(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    git(root, "add", "-A", "-f")
    git(root, "commit", "-m", "add files")
    git(root, "push", "origin", "main")


def swap(root: Path, wheels: Path, exclude: str = "", output: Path | None = None) -> int:
    args = ["swap-wheels", "--root", str(root), "--exclude", exclude, "--old-version", OLD_VERSION, "--version", NEW_VERSION, "--wheels-dir", str(wheels)]
    if output is not None:
        args += ["--github-output", str(output)]
    with contextlib.redirect_stdout(io.StringIO()):
        return pb.main(args, env=UV_ENV)


def relock(root: Path, exclude: str = "") -> int:
    with contextlib.redirect_stdout(io.StringIO()):
        return pb.main(["lock-wheels", "--root", str(root), "--exclude", exclude], env=UV_ENV)


def uv_lock_check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["uv", "lock", "--check"], cwd=root, env=UV_ENV, capture_output=True, text=True)


def loom_like(root: Path) -> bytes:
    """The wheel is tracked, and a `.pin` holds its sha256 (loom#615). Returns the old wheel."""
    old = make_wheel(OLD_VERSION)
    commit_files(root, {f".wheels/{OLD_WHEEL}": old, "scripts/ontology-wheel.pin": f"{sha256(old)}\n".encode(), "scripts/ontology-wheel.sh": b"#!/bin/sh\n"})
    return old


def bump_and_swap(root: Path, wheels: Path) -> None:
    """What the first job does for a caller that carries the wheel: the rewrite, the index, then the swap."""
    prepare_bumped(root)
    assert swap(root, wheels) == 0


TESSERA_FILES = {
    "apps/keycloak-config/Dockerfile": "FROM ghcr.io/barte-ai-services/platform-ontology:0.4.0 AS ontology\nFROM postgres:0.4.0\n",
    "docs/setup.md": (
        "git clone --branch v0.4.0 \\\n  https://github.com/barte-ai-services/platform-ontology.git\n"
        "git clone --branch v0.4.0 https://github.com/o/other-tool.git\n"
    ),
    "requirements.txt": "platform-ontology==0.4.0\nother-lib==0.4.0\nplatform-ontology-reader==0.4.0\nplatform-ontology==0.4.0.1\n",
    "Makefile": "install:\n\tpip install .wheels/platform_ontology-0.4.0-py3-none-any.whl other_lib-0.4.0-py3-none-any.whl\n",
    "CHANGELOG.md": "other-lib v0.4.0\n",
    ".github/workflows/ci.yml": "image: platform-ontology:0.4.0\n",
    "vendor/keep.md": "platform-ontology==0.4.0\n",
}


class VersionMentions(unittest.TestCase):
    """The version appears without a digest too (tessera#600): the names of the ontology carry it, nothing else does."""

    def bumped(self) -> dict[str, str]:
        with component(TESSERA_FILES) as root:
            run_bump(root, FakeRegistry([NEW_VERSION]), exclude="vendor/*")
            return {name: (root / name).read_text(encoding="utf-8") for name in TESSERA_FILES}

    def test_every_mention_of_the_old_ontology_version_becomes_the_new_one(self) -> None:
        """#129/AC-3: wheel filename, requirement, image tag and the tag of a clone of the ontology"""
        after = self.bumped()
        self.assertEqual(after["apps/keycloak-config/Dockerfile"], "FROM ghcr.io/barte-ai-services/platform-ontology:0.5.0 AS ontology\nFROM postgres:0.4.0\n")
        self.assertEqual(
            after["docs/setup.md"],
            "git clone --branch v0.5.0 \\\n  https://github.com/barte-ai-services/platform-ontology.git\n"
            "git clone --branch v0.4.0 https://github.com/o/other-tool.git\n",
        )
        self.assertEqual(after["requirements.txt"].splitlines()[0], "platform-ontology==0.5.0")
        self.assertIn(".wheels/platform_ontology-0.5.0-py3-none-any.whl other_lib-0.4.0-py3-none-any.whl", after["Makefile"])

    def test_a_version_of_another_package_with_the_same_number_does_not_change(self) -> None:
        """#129/AC-3"""
        after = self.bumped()
        self.assertEqual(after["requirements.txt"].splitlines()[1:], ["other-lib==0.4.0", "platform-ontology-reader==0.4.0", "platform-ontology==0.4.0.1"])
        self.assertEqual(after["CHANGELOG.md"], TESSERA_FILES["CHANGELOG.md"])
        self.assertIn("postgres:0.4.0", after["apps/keycloak-config/Dockerfile"])

    def test_the_excluded_files_and_the_workflow_files_keep_the_old_version(self) -> None:
        """#129/AC-3: `exclude` is honoured, and the app cannot push .github/workflows/, so that file is left as it is, not refused"""
        after = self.bumped()
        self.assertEqual(after["vendor/keep.md"], TESSERA_FILES["vendor/keep.md"])
        self.assertEqual(after[".github/workflows/ci.yml"], TESSERA_FILES[".github/workflows/ci.yml"])


class TrackedWheel(unittest.TestCase):
    """The wheel is versioned in git (loom#615): the old file leaves, the one of the image enters, the `.pin` follows."""

    def test_the_old_wheel_leaves_the_new_one_enters_and_the_pin_holds_its_sha256(self) -> None:
        """#129/AC-2"""
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            loom_like(root)
            wheels = image_wheels(Path(tmp))
            bump_and_swap(root, wheels)
            new = (wheels / NEW_WHEEL).read_bytes()
            self.assertFalse((root / ".wheels" / OLD_WHEEL).exists())
            self.assertEqual((root / ".wheels" / NEW_WHEEL).read_bytes(), new)
            self.assertEqual((root / "scripts/ontology-wheel.pin").read_text(encoding="utf-8"), f"{sha256(new)}\n")
            patch = Path(tmp) / "bump.patch"
            expected = [".ontology/index.json", ".ontology/version.yml", f".wheels/{OLD_WHEEL}", f".wheels/{NEW_WHEEL}", "scripts/ontology-wheel.pin"]
            self.assertEqual(pb.make_patch(root, ".ontology", head(root), patch), expected)
            self.assertIn(b"GIT binary patch", patch.read_bytes())
            with fresh_clone(root) as clone:
                self.assertEqual(pb.apply_patch(clone, ".ontology", patch), expected)
                self.assertEqual((clone / ".wheels" / NEW_WHEEL).read_bytes(), new)
                self.assertFalse((clone / ".wheels" / OLD_WHEEL).exists())

    def test_the_pull_request_commits_the_replacement_and_the_branch_has_one_wheel(self) -> None:
        """#129/AC-2: `open-pr` stages the new file it applied, and only it"""
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            loom_like(root)
            bump_and_swap(root, image_wheels(Path(tmp)))
            patch = Path(tmp) / "bump.patch"
            pb.make_patch(root, ".ontology", head(root), patch)
            with fresh_clone(root) as clone:
                pb.apply_patch(clone, ".ontology", patch)
                open_pr(clone, FakeForge())
            remote = Path(git(root, "remote", "get-url", "origin").strip())
            tree = git(remote, "ls-tree", "-r", "--name-only", "ci/ontology-pin-bump").splitlines()
            self.assertIn(f".wheels/{NEW_WHEEL}", tree)
            self.assertNotIn(f".wheels/{OLD_WHEEL}", tree)

    def test_the_hash_of_the_old_wheel_is_replaced_wherever_a_tracked_text_file_holds_it(self) -> None:
        """#129/AC-2: the `.pin` is found by what it holds, not by its name"""
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            old = loom_like(root)
            commit_files(root, {"docker/checksums.txt": f"wheel sha256:{sha256(old)}\n".encode()})
            wheels = image_wheels(Path(tmp))
            bump_and_swap(root, wheels)
            new_hash = sha256((wheels / NEW_WHEEL).read_bytes())
            self.assertEqual((root / "docker/checksums.txt").read_text(encoding="utf-8"), f"wheel sha256:{new_hash}\n")

    def test_an_image_without_the_wheel_of_the_new_version_fails_before_changing_anything(self) -> None:
        """#129/AC-2"""
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            loom_like(root)
            prepare_bumped(root)
            before = git(root, "status", "--porcelain")
            self.assertEqual(swap(root, image_wheels(Path(tmp), version="0.9.0")), 2)
            self.assertEqual(git(root, "status", "--porcelain"), before)
            self.assertTrue((root / ".wheels" / OLD_WHEEL).exists())

    def test_an_excluded_wheel_stays(self) -> None:
        """#129/AC-2: `exclude` takes the wheel out of the scope"""
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            loom_like(root)
            prepare_bumped(root)
            self.assertEqual(swap(root, image_wheels(Path(tmp)), exclude=".wheels/*"), 0)
            self.assertTrue((root / ".wheels" / OLD_WHEEL).exists())
            self.assertFalse((root / ".wheels" / NEW_WHEEL).exists())


class OnlyTheReplacementIsNew(unittest.TestCase):
    """`open-pr` still refuses any new file that is not the wheel taking the place of the one the patch deletes."""

    def refused(self, prepare: Callable[[Path], list[str]]) -> list[str]:
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            loom_like(root)
            bump_and_swap(root, image_wheels(Path(tmp)))
            offenders = prepare(root)
            patch = Path(tmp) / "bump.patch"
            pb.make_patch(root, ".ontology", head(root), patch)
            with fresh_clone(root) as clone:
                with self.assertRaises(pb.Refusal) as caught:
                    pb.apply_patch(clone, ".ontology", patch)
                self.assertEqual(git(clone, "status", "--porcelain"), "")
            self.assertEqual(sorted(caught.exception.files), sorted(offenders))
            return offenders

    def stage(self, root: Path, name: str, content: bytes = b"x\n", mode: int = 0o644) -> str:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(mode)
        git(root, "add", "-f", name)
        return name

    def test_a_file_the_script_staged_is_refused_and_the_replacement_is_not_named(self) -> None:
        """#129/AC-4"""
        self.refused(lambda root: [self.stage(root, "src/stray.txt")])

    def test_a_wheel_that_replaces_nothing_is_refused(self) -> None:
        """#129/AC-4: a wheel in a folder where the patch deletes none"""
        self.refused(lambda root: [self.stage(root, f"other/{NEW_WHEEL}")])

    def test_a_second_wheel_for_one_deleted_wheel_is_refused_with_the_first(self) -> None:
        """#129/AC-4: one out, one in"""
        extra = f"platform_ontology-{NEW_VERSION}-py3-none-manylinux.whl"
        self.refused(lambda root: [self.stage(root, f".wheels/{extra}"), f".wheels/{NEW_WHEEL}"])

    def test_a_wheel_with_another_mode_or_another_name_is_refused(self) -> None:
        """#129/AC-4: a regular file named as a wheel of the ontology, nothing else"""
        self.refused(lambda root: [self.stage(root, f".wheels/{NEW_WHEEL}.sh")])
        self.refused(lambda root: [self.stage(root, f".wheels/{NEW_WHEEL}", (root / ".wheels" / NEW_WHEEL).read_bytes(), 0o755)])


GUILD_PYPROJECT = (
    '[project]\nname = "guild"\nversion = "0.0.0"\nrequires-python = ">=3.10"\ndependencies = ["platform-ontology"]\n\n'
    f'[tool.uv.sources]\nplatform-ontology = {{ path = ".ontology/wheels/{OLD_WHEEL}" }}\n'
)


@contextlib.contextmanager
def guild_like(tmp: Path) -> Iterator[Path]:
    """The lock names a wheel that git does not track (guild#393): `make ontology` copies it from the image."""
    with component({"pyproject.toml": GUILD_PYPROJECT, ".gitignore": ".ontology/wheels/\n"}) as root:
        wheel = root / ".ontology/wheels" / OLD_WHEEL
        wheel.parent.mkdir(parents=True)
        wheel.write_bytes(make_wheel(OLD_VERSION))
        subprocess.run(["uv", "lock"], cwd=root, env=UV_ENV, check=True, capture_output=True)
        wheel.unlink()
        commit_files(root, {"uv.lock": (root / "uv.lock").read_bytes()})
        yield root


class LockedWheel(unittest.TestCase):
    """The lock regenerated by `uv` for the wheel of the new image (guild#393): this class runs the real `uv`."""

    @needs_uv
    def test_the_patch_carries_a_lock_that_points_at_the_new_wheel_and_passes_the_check(self) -> None:
        """#129/AC-1"""
        with tempfile.TemporaryDirectory() as tmp, guild_like(Path(tmp)) as root:
            wheels = image_wheels(Path(tmp))
            new = (wheels / NEW_WHEEL).read_bytes()
            prepare_bumped(root)
            output = Path(tmp) / "out"
            self.assertEqual(swap(root, wheels, output=output), 0)
            self.assertEqual(output.read_text(encoding="utf-8"), "uv-lock=true\n")
            self.assertEqual(relock(root), 0)
            lock = (root / "uv.lock").read_text(encoding="utf-8")
            self.assertIn(f'source = {{ path = ".ontology/wheels/{NEW_WHEEL}" }}', lock)
            self.assertIn(f'hash = "sha256:{sha256(new)}"', lock)
            self.assertNotIn(OLD_VERSION, lock.replace("0.0.0", ""))
            self.assertEqual(uv_lock_check(root).returncode, 0)
            patch = Path(tmp) / "bump.patch"
            self.assertEqual(pb.make_patch(root, ".ontology", head(root), patch), [".ontology/index.json", ".ontology/version.yml", "pyproject.toml", "uv.lock"])
            with fresh_clone(root) as clone:
                pb.apply_patch(clone, ".ontology", patch)
                (clone / ".ontology/wheels").mkdir(parents=True)
                shutil.copyfile(wheels / NEW_WHEEL, clone / ".ontology/wheels" / NEW_WHEEL)
                self.assertEqual(uv_lock_check(clone).returncode, 0)

    @needs_uv
    def test_the_lock_rewritten_as_text_alone_keeps_the_hash_of_the_old_wheel(self) -> None:
        """#129/AC-1: why `uv` regenerates the entry instead of the script editing it: `uv lock --check` passes with a stale hash"""
        with tempfile.TemporaryDirectory() as tmp, guild_like(Path(tmp)) as root:
            wheels = image_wheels(Path(tmp))
            prepare_bumped(root)
            self.assertEqual(swap(root, wheels), 0)
            lock = (root / "uv.lock").read_text(encoding="utf-8")
            self.assertNotIn(sha256((wheels / NEW_WHEEL).read_bytes()), lock)
            self.assertEqual(relock(root), 0)
            self.assertIn(sha256((wheels / NEW_WHEEL).read_bytes()), (root / "uv.lock").read_text(encoding="utf-8"))

    @needs_uv
    def test_the_wheel_is_placed_where_the_lock_points_and_stays_out_of_the_commit(self) -> None:
        """#129/AC-1"""
        with tempfile.TemporaryDirectory() as tmp, guild_like(Path(tmp)) as root:
            wheels = image_wheels(Path(tmp))
            prepare_bumped(root)
            swap(root, wheels)
            self.assertEqual((root / ".ontology/wheels" / NEW_WHEEL).read_bytes(), (wheels / NEW_WHEEL).read_bytes())
            self.assertNotIn(NEW_WHEEL, git(root, "status", "--porcelain"))


class WithoutUv(unittest.TestCase):
    LOCK = (
        'version = 1\n\n[[package]]\nname = "platform-ontology"\nversion = "0.4.0"\n'
        f'source = {{ path = ".ontology/wheels/{OLD_WHEEL}" }}\n'
    )

    def test_without_uv_the_step_fails_naming_it(self) -> None:
        """#129/AC-1"""
        with component({"uv.lock": self.LOCK}) as root, tempfile.TemporaryDirectory() as tmp:
            (root / ".ontology/wheels").mkdir(parents=True)
            (root / ".ontology/wheels" / OLD_WHEEL).write_bytes(b"x")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = pb.main(["lock-wheels", "--root", str(root)], env={"PATH": tmp})
            self.assertEqual(code, 2)
            self.assertIn("uv", err.getvalue())


class NoWheelNoLock(unittest.TestCase):
    """A caller that carries neither (gatekeeper) gets the commit it always got."""

    FILES = {"docs/a.md": f"sha256:{OLD_DIGEST}\n", "src/app.py": "print(1)\n"}

    def test_the_tree_of_the_commit_is_the_one_of_the_rewrite_alone(self) -> None:
        """#129/AC-5"""
        with component(self.FILES) as plain, component(self.FILES) as full, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(plain)
            prepare_bumped(full)
            output = Path(tmp) / "out"
            wheels = image_wheels(Path(tmp))
            self.assertEqual(swap(full, wheels, output=output), 0)
            self.assertEqual(relock(full), 0)
            self.assertEqual(output.read_text(encoding="utf-8"), "uv-lock=false\n")
            self.assertEqual(staged_tree(full), staged_tree(plain))
            patch = Path(tmp) / "bump.patch"
            self.assertEqual(pb.make_patch(full, ".ontology", head(full), patch), [".ontology/index.json", ".ontology/version.yml", "docs/a.md"])
            self.assertNotIn(b"GIT binary patch", patch.read_bytes())

    def test_an_excluded_lock_is_left_alone_and_needs_no_uv(self) -> None:
        """#129/AC-5 and AC-1: `exclude` takes the lock out of the scope"""
        lock = f'[[package]]\nname = "platform-ontology"\nversion = "0.4.0"\nsource = {{ path = ".ontology/wheels/{OLD_WHEEL}" }}\n'
        with component({"uv.lock": lock}) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            output = Path(tmp) / "out"
            self.assertEqual(swap(root, image_wheels(Path(tmp)), exclude="uv.lock", output=output), 0)
            self.assertEqual(output.read_text(encoding="utf-8"), "uv-lock=false\n")
            self.assertFalse((root / ".ontology/wheels").exists())

    def test_the_wheel_of_the_image_is_not_needed_when_nothing_uses_it(self) -> None:
        """#129/AC-5: an image without a wheel for the version does not stop a caller that carries none"""
        with component(self.FILES) as root, tempfile.TemporaryDirectory() as tmp:
            prepare_bumped(root)
            self.assertEqual(swap(root, image_wheels(Path(tmp), version="0.9.0")), 0)


class WheelSteps(unittest.TestCase):
    """The workflow's contract for the steps that swap the wheel and regenerate the lock."""

    def test_the_swap_runs_after_the_index_and_before_the_script_and_the_lock_follows_it(self) -> None:
        """#129/AC-1 and AC-2"""
        names = step_names(REWRITE_JOB)
        self.assertEqual(names[names.index("Generate the index from the new image") + 1 :][:4], [SWAP_STEP, UV_STEP, LOCK_STEP, HOOK_STEP])

    def test_the_image_wheels_are_always_copied_out_for_a_bump(self) -> None:
        """#129/AC-2: no longer only for the caller's script"""
        index = step_text("Generate the index from the new image")
        self.assertIn('docker cp "$container:/wheels" "$RUNNER_TEMP/wheels"', index)
        self.assertNotRegex(index, r'if \[ -n "\$POST_REWRITE_SCRIPT" \]')

    def test_the_swap_step_gets_the_versions_and_the_wheels_by_the_environment(self) -> None:
        """#129/AC-2: nothing of the run is interpolated in the script"""
        step = step_text(SWAP_STEP)
        self.assertIn("        id: wheels\n", step)
        self.assertIn("        if: steps.bump.outputs.bump == 'true'\n", step)
        self.assertEqual(
            step_env(step),
            {
                "CONTRACT_PATH": "${{ inputs.path }}",
                "EXCLUDE": "${{ inputs.exclude }}",
                "OLD_VERSION": "${{ steps.bump.outputs.old-version }}",
                "VERSION": "${{ steps.bump.outputs.version }}",
            },
        )
        block = run_block(step)
        self.assertNotIn("${{", block)
        self.assertIn("swap-wheels", block)
        self.assertIn('--wheels-dir "$RUNNER_TEMP/wheels"', block)
        self.assertIn('--github-output "$GITHUB_OUTPUT"', block)

    def test_uv_is_installed_pinned_and_only_when_a_lock_needs_it(self) -> None:
        """#129/AC-1 and AC-5: the callers without a lock install nothing new"""
        step = step_text(UV_STEP)
        self.assertIn("        if: steps.bump.outputs.bump == 'true' && steps.wheels.outputs.uv-lock == 'true'\n", step)
        self.assertIn(f"uses: {SETUP_UV}", step)
        self.assertIn(f'version: "{UV_VERSION_PIN}"', step)
        self.assertIn("enable-cache: false", step)

    def test_the_lock_step_runs_the_script_with_the_same_condition(self) -> None:
        """#129/AC-1"""
        step = step_text(LOCK_STEP)
        self.assertIn("        if: steps.bump.outputs.bump == 'true' && steps.wheels.outputs.uv-lock == 'true'\n", step)
        self.assertIn("lock-wheels", run_block(step))
        self.assertNotIn("${{", run_block(step))

    def test_the_bump_step_hands_the_old_version_to_the_next_ones(self) -> None:
        """#129/AC-2 and AC-3"""
        output = io.StringIO()
        with component({}) as root, tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            out.write_text("", encoding="utf-8")
            with contextlib.redirect_stdout(output):
                pb.main(["rewrite", "--root", str(root), "--github-output", str(out)], FakeRegistry(["0.5.0"]), env={"REGISTRY_TOKEN": "t"})
            self.assertIn("old-version=0.4.0\n", out.read_text(encoding="utf-8"))
            self.assertIn("version=0.5.0\n", out.read_text(encoding="utf-8"))

    def test_scripts_test_installs_the_same_uv_and_requires_it(self) -> None:
        """#129/AC-1: the lock test must run in the pipeline, not skip"""
        job = SCRIPTS_TEST.split("\n  ontology-pin-bump:\n", 1)[1].split("\n  agents-block:\n", 1)[0]
        self.assertIn(f"uses: {SETUP_UV}", job)
        self.assertIn(f'version: "{UV_VERSION_PIN}"', job)
        self.assertIn('ONTOLOGY_PIN_BUMP_REQUIRE_UV: "1"', job)
        self.assertIn(SETUP_UV, (REPO / ".github/workflows/ontology-check.yml").read_text(encoding="utf-8"))

    def test_the_header_and_the_doc_say_what_the_bump_does_with_the_wheel_and_the_lock(self) -> None:
        """#129/AC-1, AC-2 and AC-3"""
        header = WORKFLOW.split("\non:\n", 1)[0]
        for text in ("#129", "uv lock --upgrade-package platform-ontology", "wheel", ".pin", "sha256", "one out, one in", "image's /wheels"):
            with self.subTest(header=text):
                self.assertIn(text, header)
        for text in ("#129", "`uv lock --upgrade-package platform-ontology`", "`uv.lock`", ".pin", "sha256", "uma sai, uma entra", "`swap-wheels`", "`lock-wheels`", "outra versão"):
            with self.subTest(doc=text):
                self.assertIn(text, DOC)


class Doc(unittest.TestCase):
    def test_the_doc_covers_the_activation_and_the_limits(self) -> None:
        for text in ("argos-by-ahrena", "GITHUB_TOKEN", ".github/workflows/", "exclude", "repository_dispatch", "platform-ontology-released", "workflow_dispatch", "schedule", "app-private-key: ${{ secrets.ARGOS_APP_PRIVATE_KEY }}", "@<sha>"):
            with self.subTest(text=text):
                self.assertIn(text, DOC)

    def test_the_doc_covers_the_post_rewrite_input_what_the_script_receives_and_its_limits(self) -> None:
        # #126/AC-6
        for text in (INPUT, "ONTOLOGY_VERSION", "ONTOLOGY_IMAGE", "ONTOLOGY_WHEELS_DIR", "100755", "chmod +x", ".github/workflows/", "rastread", "HEAD", "código do chamador", f"{INPUT}: tools/", "GITHUB_ENV"):
            with self.subTest(text=text):
                self.assertIn(text, DOC)

    def test_the_doc_describes_the_two_jobs_and_says_exactly_what_the_script_still_has(self) -> None:
        # #126/AC-5 and AC-6
        for text in ("dois jobs", "`rewrite`", "`open-pr`", "artefato", "somente leitura", "branch padrão", "apply-patch", "make-patch"):
            with self.subTest(text=text):
                self.assertIn(text, DOC)
        for text in ("O script não recebe token nenhum", "Separar o script em outro job seria a contenção forte", "não fica contido", "antes de o token do app existir"):
            with self.subTest(absent=text):
                self.assertNotIn(text, DOC)


if __name__ == "__main__":
    unittest.main()
