#!/usr/bin/env python3
"""Opens the pull request that bumps a component's platform-ontology pin (barte-ai-services/.github#89, plan #91).

Stdlib only: ontology-pin-bump.yml runs this script, and ontology_conformance.py (same folder) generates the index.

    ontology_pin_bump.py rewrite --root DIR [--path .ontology] [--exclude GLOBS] [--github-output FILE]
                                       the latest published version of the image against the pin: equal, nothing changes;
                                       behind, the pin is rewritten in every tracked file (REGISTRY_TOKEN in the environment)
    ontology_pin_bump.py open-pr --root DIR --repository OWNER/NAME [--path .ontology]
                                       publishes the working tree as one commit through the GitHub API, as the app (the forge
                                       signs it), moves the fixed branch to it and opens or updates the one pull request
                                       (GH_TOKEN and APP_SLUG in the environment)
    ontology_pin_bump.py swap-wheels --root DIR --old-version V --version V --wheels-dir DIR [--path .ontology] [--exclude GLOBS]
                                       [--github-output FILE]
                                       #129: the tracked wheel of the old version is replaced by the image's, the hash that
                                       named it follows, and the wheel a `uv.lock` points at is placed (untracked); writes uv-lock=true|false
    ontology_pin_bump.py lock-wheels --root DIR [--path .ontology] [--exclude GLOBS]
                                       #129: `uv lock --upgrade-package platform-ontology` beside each `uv.lock` that names the wheel
    ontology_pin_bump.py check-hook --root DIR --script PATH
                                       the caller's post-rewrite script (#126): a relative path, no `..`, a regular file
                                       tracked by git with the executable bit (mode 100755); prints it normalized, else exit 2
    ontology_pin_bump.py make-patch --root DIR --base SHA --output FILE [--path .ontology]
                                       first job (#126): the changes to tracked files, and the contract's index.json, as one
                                       binary patch against the commit the run checked out (the caller's script has run)
    ontology_pin_bump.py apply-patch --root DIR --patch FILE [--path .ontology]
                                       second job (#126): the patch is data of a job that ran the caller's code; it is applied
                                       to a fresh checkout only if every path is a tracked file of that commit (or the index.json),
                                       none under .github/workflows/, no link, else exit 1

The registry token and the app token travel in the environment, never in argv. The app token goes only to the GitHub API:
git here does local work (index, diff, write-tree), never a fetch, a commit or a push (barte-ai-services/.github#148).

Exit codes: 0 done (or up to date), 1 a refusal (a workflow file would change), 2 usage or a bad input.
"""

from __future__ import annotations

import argparse
import base64
import fnmatch
import json
import os
import posixpath
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import ontology_conformance as oc
import ontology_wheels as ow

# reason: JSON from the forge, untyped by design (#91)
Json = dict[str, Any]
# reason: the opener is urllib's `urlopen` or a test fake; both are called with a Request and return a context manager (#91)
Opener = Callable[[Any], Any]

BRANCH = "ci/ontology-pin-bump"
ISSUE = "barte-ai-services/.github#89"
WORKFLOWS_DIR = ".github/workflows/"
EXECUTABLE_MODE = "100755"
MANIFEST_ACCEPT = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)
DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
API = "https://api.github.com"


class GitFailure(oc.InputError):
    """A git command that exited non-zero."""


class ApiError(oc.InputError):
    """The forge answered a call with a failure; `status` is the HTTP status, or 0 when there was no answer."""

    def __init__(self, kind: str, value: object, status: int) -> None:
        super().__init__(kind, value)
        self.status = status


class Refusal(Exception):
    """The bump cannot be done as is: exit 1. `files` are the offenders."""

    def __init__(self, message: str, files: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.files = list(files)


@dataclass(frozen=True)
class Latest:
    version: str
    digest: str

    def image(self, ref: oc.ImageRef) -> str:
        return f"{ref.registry}/{ref.repository}:{self.version}@{self.digest}"


@dataclass(frozen=True)
class Bump:
    """The result of `rewrite`: nothing to do (`new_image` is None), or the files it changed."""

    old_image: str
    new_image: str | None
    version: str
    changed: tuple[str, ...] = ()
    old_version: str = ""


# --- the registry -------------------------------------------------------------------------------------------------


def bearer_token(ref: oc.ImageRef, token: str, user: str, opener: Opener) -> str:
    scope = urllib.parse.quote(f"repository:{ref.repository}:pull", safe=":/")
    basic = base64.b64encode(f"{user}:{token}".encode()).decode()
    with opener(oc.authorized(f"https://{oc.REGISTRY}/token?service={oc.REGISTRY}&scope={scope}", f"Basic {basic}")) as response:
        bearer = json.loads(response.read())["token"]
    if not isinstance(bearer, str):
        raise TypeError("token")
    return bearer


def fetch_digest(ref: oc.ImageRef, tag: str, token: str, user: str, opener: Opener) -> str:
    """The `Docker-Content-Digest` of the tag's manifest: the multi-arch index when there is one."""
    try:
        bearer = bearer_token(ref, token, user, opener)
        request = oc.authorized(f"https://{oc.REGISTRY}/v2/{ref.repository}/manifests/{tag}", f"Bearer {bearer}")
        request.method = "HEAD"
        request.add_header("Accept", MANIFEST_ACCEPT)
        with opener(request) as response:
            digest = response.headers.get("Docker-Content-Digest", "")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        cause = error.code if isinstance(error, urllib.error.HTTPError) else type(error).__name__
        raise oc.InputError("não consegui ler o digest da tag no ghcr.io", f"{ref.repository}:{tag} ({cause})") from None
    if not DIGEST_PATTERN.fullmatch(digest):
        raise oc.InputError("o registro não devolveu um Docker-Content-Digest válido", digest)
    return digest


def resolve_latest(ref: oc.ImageRef, token: str, user: str, opener: Opener) -> Latest:
    """The highest semver tag of the image and its digest."""
    tags = oc.fetch_tags(ref, token, user, opener)
    latest = oc.latest_version(tags)
    if latest is None:
        raise oc.InputError("a imagem não tem nenhuma tag semver publicada", len(tags))
    tag = next(tag for tag in tags if oc.semver(tag) == latest)
    return Latest(tag, fetch_digest(ref, tag, token, user, opener))


# --- the rewrite --------------------------------------------------------------------------------------------------


def index_modes(root: Path) -> dict[str, str]:
    """Every path of git's index with its mode: `100644` and `100755` files, `120000` symlinks, `160000` submodules."""
    out = subprocess.run(["git", "ls-files", "-z", "--stage"], cwd=root, capture_output=True, check=True).stdout
    modes = {}
    for entry in out.split(b"\0"):
        meta, _, name = entry.partition(b"\t")
        if name:
            modes[name.decode("utf-8", "surrogateescape")] = meta.split()[0].decode()
    return modes


def tracked_files(root: Path) -> list[str]:
    # #126: submodules and symlinks hold no text of ours
    return [name for name, mode in index_modes(root).items() if mode not in ("160000", "120000")]


def excluded(name: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def split_globs(text: str) -> list[str]:
    return text.split()


read_text = ow.read_text


def scope(root: Path, contract: str, patterns: Sequence[str]) -> list[str]:
    """The tracked files the rewrite may touch: not the contract's index.json and not the `exclude` globs."""
    index = f"{contract.strip('/')}/index.json"
    return [name for name in tracked_files(root) if name != index and not excluded(name, patterns)]


def rewrite(root: Path, contract: str, patterns: Sequence[str], old: oc.ImageRef, latest: Latest) -> list[str]:
    """Replace the whole old reference, then the old digest left over, then (#129) the old version where a name of the ontology holds it.

    Every file of the scope; a wheel and a binary are skipped. Returns the files changed."""
    old_digest = old.digest
    old_hex = old_digest.removeprefix("sha256:")
    files = scope(root, contract, patterns)
    texts = {name: None if name.endswith(".whl") else read_text(root / name) for name in files}  # #129: a wheel is not text
    blocked = [name for name, text in texts.items() if name.startswith(WORKFLOWS_DIR) and text is not None and old_hex in text]
    if blocked:
        raise Refusal(
            "o digest antigo está em arquivo de .github/workflows/, e o app que abre o PR não tem a permissão `workflows`. "
            "Faça o arquivo ler a imagem do version.yml e rode o bump de novo",
            blocked,
        )
    new = latest.image(old)
    old_full = f"{old.registry}/{old.repository}:{old.tag}@{old_digest}"
    image_name = old.repository.rsplit("/", 1)[-1]
    old_bare = f"{image_name}:{old.tag}@{old_digest}"
    new_bare = f"{image_name}:{latest.version}@{latest.digest}"
    versions = ow.Versions(old.tag, latest.version)
    changed: list[str] = []
    for name, text in texts.items():
        if text is None:
            continue
        updated = text.replace(old_full, new).replace(old_bare, new_bare).replace(old_digest, latest.digest) if old_hex in text else text
        if not name.startswith(WORKFLOWS_DIR):  # #129/AC-3: the app cannot push these, and only the digest makes the bump refuse
            updated = ow.rewrite_versions(updated, versions)
        if updated != text:
            with (root / name).open("w", encoding="utf-8", newline="") as handle:
                handle.write(updated)
            changed.append(name)
    return changed


def write_pin(root: Path, contract: str, old_image: str, new_image: str) -> None:
    """The image of version.yml is rewritten by `image:` even when no other file carries the reference."""
    name = f"{contract.strip('/')}/version.yml"
    text = read_text(root / name) or ""
    if old_image not in text:
        raise oc.InputError("o version.yml não tem a imagem do pin como texto, e o bump não sabe trocá-la", name)
    with (root / name).open("w", encoding="utf-8", newline="") as handle:
        handle.write(text.replace(old_image, new_image))


def bump(root: Path, contract: str, patterns: Sequence[str], token: str, user: str, opener: Opener) -> Bump:
    """#91/AC-1 to AC-3 and AC-5: nothing when the pin is on the latest version, else the pin rewritten everywhere."""
    version_file = root / contract / "version.yml"
    text = oc.read_text(version_file)
    pin = oc.read_version(text)
    old = oc.parse_image(pin.image)
    current = oc.semver(old.tag)
    if current is None:
        raise oc.InputError("a versão fixada não é semver", old.tag)
    latest = resolve_latest(old, token, user, opener)
    newest = oc.semver(latest.version)
    if newest is None or newest <= current:
        return Bump(pin.image, None, old.tag)
    changed = rewrite(root, contract, patterns, old, latest)
    version_name = f"{contract.strip('/')}/version.yml"
    if version_name not in changed:
        # a version.yml that is excluded or does not carry the full reference still has to move
        write_pin(root, contract, pin.image, latest.image(old))
        changed.append(version_name)
    return Bump(pin.image, latest.image(old), latest.version, tuple(sorted(set(changed))), old.tag)


# --- #126: the caller's script ------------------------------------------------------------------------------------


def check_hook_script(root: Path, script: str) -> str:
    """#126/AC-4: the normalized path of a tracked, executable, regular file of the caller; anything else is refused.

    It runs before any code of the caller's does, and again right before the script runs. The path is looked up by
    name in git's index (no pathspec, so `*` and `?` match nothing), and the working tree must still hold that file.
    """
    if not script or os.path.isabs(script) or ".." in Path(script).parts:
        raise oc.InputError("o script deve ser um caminho relativo, sem ..", script)
    name = posixpath.normpath(script)
    try:
        mode = index_modes(root).get(name)
    except (subprocess.CalledProcessError, OSError):
        raise oc.InputError("não consegui ler o índice do git do chamador", "") from None
    if mode is None:
        raise oc.InputError("o script não é um arquivo rastreado pelo git do chamador", script)
    if mode != EXECUTABLE_MODE:
        raise oc.InputError("o script deve ser um arquivo regular executável (modo 100755 no git; use `git add --chmod=+x`)", f"{script} ({mode})")
    path = root / name
    if path.is_symlink() or not path.is_file() or path.resolve() != root.resolve() / name:
        raise oc.InputError("o script não é um arquivo regular na árvore de trabalho", script)
    return name


# --- #126: the hand-over between the two jobs --------------------------------------------------------------------


def git_bytes(args: list[str], cwd: Path, data: bytes | None = None) -> bytes:
    """git's stdout as bytes (a patch must keep its line endings); hooks off, as in `default_git`."""
    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, input=data, capture_output=True)
    if result.returncode != 0:
        raise GitFailure("o git falhou", f"git {args[0]} ({result.stderr.decode('utf-8', 'replace').strip()})")
    return result.stdout


def patch_paths(root: Path, data: bytes) -> list[str]:
    """Every path the patch touches, as git reads it (`apply --numstat -z`): both sides of a rename or a copy."""
    tokens = git_bytes(["apply", "--numstat", "-z"], root, data).decode("utf-8", "surrogateescape").split("\0")
    paths: list[str] = []
    index = 0
    while index < len(tokens) and tokens[index]:
        meta = tokens[index].split("\t", 2)
        if len(meta) == 3 and meta[2] == "":  # a rename or a copy: `added<TAB>deleted<TAB>` then the two names (#126)
            paths += tokens[index + 1 : index + 3]
            index += 3
        else:
            paths.append(meta[-1])
            index += 1
    return sorted(set(paths))


LINK_MODES = ("120000", "160000")
SUMMARY_MODE = re.compile(r"^ (?:(create|delete) mode (\d+)|mode change \d+ => (\d+)) (.+)$")


def summary_entries(root: Path, data: bytes) -> list[tuple[str, str, str]]:
    """What `apply --summary` says of each path: (`create`, `delete` or `change`, the mode it has or gets, the path)."""
    entries = []
    for line in git_bytes(["apply", "--summary"], root, data).decode("utf-8", "replace").splitlines():
        match = SUMMARY_MODE.match(line)
        if match:
            entries.append((match.group(1) or "change", match.group(2) or match.group(3), match.group(4)))
    return entries


def linked_paths(entries: Sequence[tuple[str, str, str]]) -> list[str]:
    """The paths the patch makes a symlink (120000) or a submodule (160000)."""
    return sorted({name for _, mode, name in entries if mode in LINK_MODES})


def stage_wheel_replacements(root: Path, contract: str, git: GitRunner) -> None:
    """#129/AC-2: the wheel of the new version beside a tracked wheel that is gone is the one new file a bump commits.

    `add -u` stages the removal and not the file that took its place; this adds it by name (`-f`: a `.gitignore` for
    wheels must not keep it out), and only where a tracked wheel of the ontology was deleted.
    """
    clean: dict[str, str] = {}
    deleted = [name for name in git(["diff", "--cached", "--diff-filter=D", "--name-only", "-z"], root, clean).split("\0") if name]
    if not deleted:
        return
    new_tag = oc.parse_image(oc.read_version(oc.read_text(root / contract / "version.yml")).image).tag
    for name in ow.replacement_wheels(root, deleted, new_tag, set(tracked_files(root))):
        git(["add", "-f", "--", name], root, clean)


def make_patch(root: Path, contract: str, base: str, output: Path) -> list[str]:
    """#126/AC-3: the tracked files the caller's script changed, and the index.json, as a patch against `base`.

    What `open-pr` stages (`add -u`, then the index by name) is staged here, in the first job, and the diff against the
    commit the run checked out is what the second job gets. The script must not have moved HEAD: a commit of its own
    would leave the patch with only part of what it did.
    """
    clean: dict[str, str] = {}
    if default_git(["rev-parse", "HEAD"], root, clean).strip() != default_git(["rev-parse", "--verify", f"{base}^{{commit}}"], root, clean).strip():
        raise oc.InputError("o script moveu o HEAD: não commite nem troque de branch, o PR é montado sobre o commit do run", base)
    default_git(["add", "-u", "--", "."], root, clean)
    default_git(["add", "--", f"{contract.strip('/')}/index.json"], root, clean)
    stage_wheel_replacements(root, contract, default_git)
    data = git_bytes(["diff", "--cached", "--binary", "--full-index", "--no-renames", base], root)
    if not data:
        raise oc.InputError("não há nada para commitar", "")
    paths = patch_paths(root, data)
    refuse_workflow_changes(paths)
    output.write_bytes(data)
    return paths


def validate_patch(root: Path, contract: str, patch: Path) -> list[str]:
    """#126/AC-3 and AC-5: the paths of a patch from a job that ran the caller's code, if every one is acceptable.

    Acceptable is a file tracked at the commit `root` has checked out, the contract's index.json, or (#129/AC-2 and AC-4)
    the one new wheel of the ontology that takes the place of a tracked wheel the patch deletes in the same folder; never
    a path under .github/workflows/ (the app has no `workflows` permission), never a symlink or a submodule.
    """
    try:
        data = patch.read_bytes()
    except OSError:
        raise oc.InputError("não consegui ler o patch", patch.name) from None
    if not data.strip():
        raise oc.InputError("o patch está vazio", patch.name)
    paths = patch_paths(root, data)
    refuse_workflow_changes(paths)
    tracked = set(tracked_files(root))
    entries = summary_entries(root, data)
    created = {name: mode for kind, mode, name in entries if kind == "create"}
    removed = [name for kind, _, name in entries if kind == "delete" and name in tracked]
    allowed = {*tracked, f"{contract.strip('/')}/index.json", *ow.allowed_replacements(created, removed)}
    outside = [name for name in paths if name not in allowed]
    if outside:
        raise Refusal(
            "o patch muda arquivo que o commit não rastreia (só arquivo rastreado, o index.json do contrato e a wheel da ontologia que troca a antiga entram no PR)", outside
        )
    links = linked_paths(entries)
    if links:
        raise Refusal("o patch cria um symlink ou um submódulo, e só arquivo regular entra no PR", links)
    return paths


def apply_patch(root: Path, contract: str, patch: Path) -> list[str]:
    """Validate, then apply to the working tree (not the index: `open-pr` stages it as it always did). All or nothing."""
    paths = validate_patch(root, contract, patch)
    git_bytes(["apply", "--whitespace=nowarn", "--", str(patch.resolve())], root)
    return paths


# --- the pull request ---------------------------------------------------------------------------------------------


def title_for(version: str) -> str:
    return f"ci: bump platform-ontology to {version}"


def body_for(old: oc.ImageRef, new: oc.ImageRef, files: Sequence[str]) -> str:
    listed = "\n".join(f"- `{name}`" for name in files)
    return (
        f"Sobe o pin da imagem `platform-ontology` de {old.tag} para {new.tag}.\n\n"
        f"- versão: {old.tag} -> {new.tag}\n"
        f"- digest: `{old.digest}` -> `{new.digest}`\n\n"
        f"Arquivos alterados:\n{listed}\n\n"
        f"Refs {ISSUE}\n\n"
        "Aberto pelo workflow ontology-pin-bump. O `index.json` foi gerado de novo a partir da imagem nova.\n"
    )


def refuse_workflow_changes(files: Sequence[str]) -> None:
    """#126/AC-3: the caller's script changed a workflow file; the app has no `workflows` permission, so its push would be rejected."""
    blocked = [name for name in files if name.startswith(WORKFLOWS_DIR)]
    if blocked:
        raise Refusal("o script do chamador alterou arquivo de .github/workflows/, e o app que abre o PR não tem a permissão `workflows`", blocked)


def api_call(opener: Opener, method: str, url: str, token: str, payload: Json | None = None) -> Any:  # reason: JSON from the forge (#91)
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, method=method)
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with opener(request) as response:
            raw = response.read()
        return json.loads(raw) if raw else None
    except (OSError, ValueError) as error:
        status = error.code if isinstance(error, urllib.error.HTTPError) else 0
        cause = status or type(error).__name__
        raise ApiError("a chamada à API do GitHub falhou", f"{method} {urllib.parse.urlsplit(url).path} ({cause})", status) from None


GitRunner = Callable[[list[str], Path, dict[str, str]], str]


def default_git(args: list[str], cwd: Path, env: dict[str, str]) -> str:
    # core.hooksPath: a hook planted in the checkout (by the caller's script, #126) must not run in the staging
    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True)
    if result.returncode != 0:
        # git's stderr names the remote and the refs, never the token (it travels in the environment)
        raise GitFailure("o git falhou", f"git {args[0]} ({result.stderr.strip()})")
    return result.stdout


@dataclass(frozen=True)
class Forge:
    """The repository on the GitHub API, called with the app token (it never reaches git or argv)."""

    opener: Opener
    token: str
    repository: str
    api: str = API

    def call(self, method: str, path: str, payload: Json | None = None) -> Any:  # reason: JSON from the forge (#91)
        return api_call(self.opener, method, f"{self.api}/repos/{self.repository}{path}", self.token, payload)

    def branch_sha(self, name: str) -> str | None:
        """The commit a branch points to, or None when it does not exist."""
        try:
            return str(self.call("GET", f"/git/ref/heads/{name}")["object"]["sha"])
        except ApiError as error:
            if error.status == 404:
                return None
            raise


@dataclass(frozen=True)
class Tip:
    """The commit the bump branch points to on the forge, and the tree it holds."""

    sha: str
    tree: str


def read_bump_tip(forge: Forge, email: str) -> Tip | None:
    """#148/AC-3: the lease. The branch is the app's to overwrite only while its commit is the app's (None: no branch yet).

    The app's identity is the email GitHub gives a commit made with its token; the commits the previous version left
    (a local commit under the same email) carry the same one, so those branches stay updatable.
    """
    sha = forge.branch_sha(BRANCH)
    if sha is None:
        return None
    commit = forge.call("GET", f"/git/commits/{sha}")
    if commit["author"]["email"] != email:
        raise oc.InputError("a branch do bump tem um commit que não é do app, e o bump não o sobrescreve", BRANCH)
    return Tip(sha, commit["tree"]["sha"])


@dataclass(frozen=True)
class Change:
    """One path the index changes against HEAD: `mode` is the new one (the old one for a deletion), `sha` the new blob."""

    status: str
    mode: str
    sha: str
    path: str


def staged_changes(root: Path, git: GitRunner) -> list[Change]:
    raw = git(["diff", "--cached", "--raw", "-z", "--no-renames", "--no-abbrev", "HEAD"], root, {}).split("\0")
    changes = []
    for meta, path in zip(raw[0::2], raw[1::2], strict=False):
        old_mode, new_mode, _, new_sha, status = meta.removeprefix(":").split()
        changes.append(Change(status, old_mode if status == "D" else new_mode, new_sha, path))
    return changes


def tree_entry(forge: Forge, root: Path, change: Change) -> Json:
    """#148/AC-4: one entry of the new tree. A file goes up whole, as a base64 blob (a wheel is binary); a deletion has no sha."""
    kind = "commit" if change.mode == "160000" else "blob"  # a submodule is a link to a commit, with nothing to upload (#148)
    entry: Json = {"path": change.path, "mode": change.mode, "type": kind, "sha": None}
    if change.status == "D":
        return entry
    if kind == "commit":
        return {**entry, "sha": change.sha}
    content = base64.b64encode(git_bytes(["cat-file", "blob", change.sha], root)).decode()
    return {**entry, "sha": forge.call("POST", "/git/blobs", {"content": content, "encoding": "base64"})["sha"]}


def create_commit(forge: Forge, root: Path, git: GitRunner, message: str) -> str:
    """#148/AC-1 and AC-3: a tree on the base's tree, and one commit on the base (HEAD, the tip of the default branch).

    The request names no author, committer or signature: GitHub signs a commit made with an app token only when it fills
    the identity itself. The answer is read, and an unverified commit is refused before the branch can point to it.
    """
    entries = [tree_entry(forge, root, change) for change in staged_changes(root, git)]
    base = git(["rev-parse", "HEAD"], root, {}).strip()
    base_tree = git(["rev-parse", "HEAD^{tree}"], root, {}).strip()
    tree = forge.call("POST", "/git/trees", {"base_tree": base_tree, "tree": entries})["sha"]
    commit = forge.call("POST", "/git/commits", {"message": message, "tree": tree, "parents": [base]})
    verification = commit.get("verification") or {}
    if verification.get("verified") is not True:
        raise oc.InputError("o GitHub não assinou o commit do bump, e o bump não publica commit sem assinatura", verification.get("reason", ""))
    return str(commit["sha"])


def move_branch(forge: Forge, sha: str, lease: Tip | None) -> None:
    """#148/AC-3: create the branch, or force it from the tip the lease read to `sha`, never over another.

    The REST update has no compare-and-swap, so the tip is read again right before the PATCH and a moved tip is
    refused. A push that lands in the few milliseconds between that read and the PATCH is still overwritten: that
    residual window is the price of the REST path (`git push --force-with-lease` checked and updated in one step).
    Creating the ref is exact: the forge answers 422 for one that exists.
    """
    ref = f"refs/heads/{BRANCH}"
    if lease is None:
        try:
            forge.call("POST", "/git/refs", {"ref": ref, "sha": sha})
        except ApiError as error:
            if error.status == 422:
                raise oc.InputError("a branch do bump apareceu enquanto o commit era criado, e o bump não a sobrescreve", BRANCH) from None
            raise
        return
    if forge.branch_sha(BRANCH) != lease.sha:
        raise oc.InputError("a branch do bump mudou depois da leitura, e o bump não sobrescreve o que não leu", BRANCH)
    forge.call("PATCH", f"/git/{ref}", {"sha": sha, "force": True})


def stage_bump(root: Path, contract: str, git: GitRunner) -> list[str]:
    """The index of the bump: tracked changes, the contract's index.json and the wheel replacements. Returns the files."""
    clean: dict[str, str] = {}
    git(["add", "-u", "--", "."], root, clean)
    git(["add", "--", f"{contract.strip('/')}/index.json"], root, clean)
    stage_wheel_replacements(root, contract, git)
    files = sorted(line for line in git(["diff", "--cached", "--name-only"], root, clean).splitlines() if line)
    if not files:
        raise oc.InputError("não há nada para commitar", "")
    refuse_workflow_changes(files)
    return files


def upsert_pull_request(forge: Forge, base: str, payload: Json) -> Json:
    owner = forge.repository.split("/", 1)[0]
    head = urllib.parse.quote(f"{owner}:{BRANCH}", safe=":")
    open_prs = forge.call("GET", f"/pulls?state=open&head={head}")
    pr: Json
    if open_prs:
        pr = forge.call("PATCH", f"/pulls/{open_prs[0]['number']}", payload)
    else:
        pr = forge.call("POST", "/pulls", {**payload, "head": BRANCH, "base": base})
    return pr


def open_pull_request(
    root: Path,
    contract: str,
    repository: str,
    token: str,
    slug: str,
    opener: Opener,
    git: GitRunner = default_git,
    api: str = API,
) -> Json:
    """#91/AC-2 and AC-4, #148: publish the commit through the API (the forge signs it), then create the PR or update the open one."""
    forge = Forge(opener, token, repository, api)
    clean: dict[str, str] = {}
    old_text = git(["show", f"HEAD:{contract.strip('/')}/version.yml"], root, clean)
    old = oc.parse_image(oc.read_version(old_text).image)
    new = oc.parse_image(oc.read_version(oc.read_text(root / contract / "version.yml")).image)
    files = stage_bump(root, contract, git)
    user = api_call(opener, "GET", f"{api}/users/{urllib.parse.quote(slug + '[bot]')}", token)
    email = f"{user['id']}+{slug}[bot]@users.noreply.github.com"
    base = api_call(opener, "GET", f"{api}/repos/{repository}", token)["default_branch"]
    # the bump is built on the tip of the default branch: a manual run on another branch must not publish that history (#91)
    if forge.branch_sha(base) != git(["rev-parse", "HEAD"], root, clean).strip():
        raise oc.InputError("o bump parte da ponta da branch padrão, e o checkout não está nela", base)
    tip = read_bump_tip(forge, email)
    if tip is None or tip.tree != git(["write-tree"], root, clean).strip():  # an equal tree: nothing to publish (#148/AC-3)
        message = f"{title_for(new.tag)}\n\nRefs {ISSUE}\n\nCo-Authored-By: {slug}[bot] <{email}>\n"
        move_branch(forge, create_commit(forge, root, git, message), tip)
    return upsert_pull_request(forge, base, {"title": title_for(new.tag), "body": body_for(old, new, files)})


# --- the commands -------------------------------------------------------------------------------------------------


def registry_credentials(environ: Mapping[str, str]) -> tuple[str, str]:
    token = environ.get("REGISTRY_TOKEN", "")
    if not token:
        raise oc.InputError("REGISTRY_TOKEN não está no ambiente", "")
    return token, environ.get("GITHUB_ACTOR", "github-actions")


def append_output(path: Path | None, values: dict[str, str]) -> None:
    if path is None:
        return
    with path.open("a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def command_rewrite(args: argparse.Namespace, opener: Opener, environ: Mapping[str, str]) -> int:
    token, user = registry_credentials(environ)
    result = bump(args.root, args.path, split_globs(args.exclude), token, user, opener)
    if result.new_image is None:
        print(f"O pin {result.version} já é a última versão publicada. Nada a fazer.")
        append_output(args.github_output, {"bump": "false"})
        return 0
    print(f"Pin {result.old_image} -> {result.new_image}")
    for name in result.changed:
        print(f"  alterado: {name}")
    append_output(args.github_output, {"bump": "true", "image": result.new_image, "version": result.version, "old-version": result.old_version})
    return 0


def command_open_pr(args: argparse.Namespace, opener: Opener, environ: Mapping[str, str]) -> int:
    token = environ.get("GH_TOKEN", "")
    slug = environ.get("APP_SLUG", "")
    if not token or not slug:
        raise oc.InputError("GH_TOKEN e APP_SLUG precisam estar no ambiente", "")
    pr = open_pull_request(args.root, args.path, args.repository, token, slug, opener)
    print(f"PR #{pr['number']}: {pr['html_url']}")
    return 0


def command_swap_wheels(args: argparse.Namespace) -> int:
    """#129/AC-1 and AC-2: the tracked wheel and its hash, then the wheel where a lock points; says whether a lock needs `uv`."""
    names = scope(args.root, args.path, split_globs(args.exclude))
    versions = ow.Versions(args.old_version, args.version)
    changed = ow.swap_tracked(args.root, names, versions, args.wheels_dir)
    targets = ow.lock_targets(args.root, names)
    placed = ow.place_lock_wheels(args.root, targets, versions, args.wheels_dir)
    for name in sorted(set(changed)):
        print(f"  alterado: {name}")
    for name in placed:
        print(f"  wheel colocada, fora do commit: {name}")
    append_output(args.github_output, {"uv-lock": "true" if targets else "false"})
    return 0


def command_lock_wheels(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    """#129/AC-1: `uv lock --upgrade-package platform-ontology` beside each `uv.lock` that names the wheel."""
    names = scope(args.root, args.path, split_globs(args.exclude))
    for lock in ow.run_uv_lock(args.root, ow.lock_targets(args.root, names), environ):
        print(f"  alterado: {lock}")
    return 0


def command_check_hook(args: argparse.Namespace) -> int:
    print(check_hook_script(args.root, args.script))
    return 0


def command_make_patch(args: argparse.Namespace) -> int:
    for name in make_patch(args.root, args.path, args.base, args.output):
        print(f"  alterado: {name}")
    return 0


def command_apply_patch(args: argparse.Namespace) -> int:
    for name in apply_patch(args.root, args.path, args.patch):
        print(f"  alterado: {name}")
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = top.add_subparsers(dest="command", required=True)
    for name in ("rewrite", "open-pr", "make-patch", "apply-patch", "swap-wheels", "lock-wheels"):
        command = sub.add_parser(name)
        command.add_argument("--root", type=Path, default=Path("."))
        command.add_argument("--path", default=".ontology")
    for name in ("rewrite", "swap-wheels", "lock-wheels"):
        sub.choices[name].add_argument("--exclude", default="")
    for name in ("rewrite", "swap-wheels"):
        sub.choices[name].add_argument("--github-output", type=Path, default=None)
    sub.choices["swap-wheels"].add_argument("--old-version", required=True)
    sub.choices["swap-wheels"].add_argument("--version", required=True)
    sub.choices["swap-wheels"].add_argument("--wheels-dir", type=Path, required=True)
    sub.choices["open-pr"].add_argument("--repository", required=True)
    sub.choices["make-patch"].add_argument("--base", required=True)
    sub.choices["make-patch"].add_argument("--output", type=Path, required=True)
    sub.choices["apply-patch"].add_argument("--patch", type=Path, required=True)
    hook = sub.add_parser("check-hook")
    hook.add_argument("--root", type=Path, default=Path("."))
    hook.add_argument("--script", required=True)
    return top


def printable(name: str) -> str:
    """A path from a patch (data of a job that ran the caller's code) is escaped when it holds a line break or a control character."""
    return name if name.isprintable() else repr(name)


def main(argv: Sequence[str] | None = None, opener: Opener | None = None, env: dict[str, str] | None = None) -> int:
    args = parser().parse_args(argv)
    environ = os.environ if env is None else env
    try:
        if args.command == "check-hook":
            return command_check_hook(args)
        if os.path.isabs(args.path) or ".." in Path(args.path).parts:
            raise oc.InputError("path deve ser relativo e sem ..", args.path)
        args.path = posixpath.normpath(args.path)
        if args.command == "make-patch":
            return command_make_patch(args)
        if args.command == "apply-patch":
            return command_apply_patch(args)
        if args.command == "swap-wheels":
            return command_swap_wheels(args)
        if args.command == "lock-wheels":
            return command_lock_wheels(args, environ)
        use = opener or oc.registry_opener
        return command_rewrite(args, use, environ) if args.command == "rewrite" else command_open_pr(args, use, environ)
    except oc.InputError as error:
        print(error.annotation(), file=sys.stderr)
        return 2
    except Refusal as error:
        print(f"::error::{error}: {', '.join(printable(name) for name in error.files)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
