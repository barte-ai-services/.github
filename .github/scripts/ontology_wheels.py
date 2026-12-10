"""The wheel of the platform-ontology, the lock that names it and every mention of its version
(barte-ai-services/.github#129, parent #128). Stdlib only, apart from the `uv` binary that `run_uv_lock` calls.

ontology_pin_bump.py uses this module in the `rewrite` job (the text of the version, the tracked wheel, the lock) and in
`open-pr` (the one new file the patch may carry: the wheel that takes the place of the one it deletes).
"""

from __future__ import annotations

import hashlib
import posixpath
import re
import shutil
import subprocess
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import ontology_conformance as oc

# #129: the names the ontology goes by: the wheel `platform_ontology-<v>-...`, the sdist, the requirement, the image
NAME = r"platform[-_.]ontology"
VERSION_END = r"(?![0-9A-Za-z]|\.\d)"  # #129: `0.4.0` is not the start of `0.4.01`, `0.4.0rc1` or `0.4.0.1`
WHEEL = re.compile(r"(?:(?P<dir>.+)/)?platform_ontology-(?P<version>[^-/]+)-(?P<tags>[^/]+)\.whl")
REPLACEMENT_MODE = "100644"
LOCK_NAME = "uv.lock"
PACKAGE = "platform-ontology"
# #129: `--branch v0.4.0`, `-b v0.4.0`, `checkout v0.4.0`, `...platform-ontology.git@v0.4.0`, `.../tree/v0.4.0`
REF_PREFIX = r"(?:(?:--branch|--tag)(?:=|\s+)|-b\s+|\bcheckout\s+|@|/)"
LOGICAL_LINE = re.compile(r"(?:[^\n]|(?<=\\)\n)+")
REPOSITORY = re.compile(r"(?<![\w-])platform-ontology(?![\w-])", re.IGNORECASE)
PACKAGE_BLOCK = re.compile(r"(?ms)^\[\[package\]\]\n(.*?)(?=^\[\[|\Z)")
BLOCK_NAME = re.compile(r'(?m)^name = "([^"]+)"$')
BLOCK_PATH = re.compile(r'(?m)^source = \{ path = "([^"]+)" \}$')


@dataclass(frozen=True)
class Versions:
    old: str
    new: str


@dataclass(frozen=True)
class LockTarget:
    """A `uv.lock` (path relative to the checkout) and the wheel of the ontology it points at (same base)."""

    lock: str
    wheel: str


def read_text(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            return handle.read()
    except (UnicodeDecodeError, OSError):
        return None


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- #129: the version, in text -----------------------------------------------------------------------------------


def rewrite_versions(text: str, versions: Versions) -> str:
    """#129/AC-3: the old version of the ontology becomes the new one where a name of the ontology holds it.

    Anchored on the ontology's names and never on the number alone: `other-lib==0.4.0` and `postgres:0.4.0` stay.
    """
    old = re.escape(versions.old) + VERSION_END
    named = re.compile(rf"(?<![\w-])(?P<head>{NAME}(?:-|\s*===?\s*|:)){old}", re.IGNORECASE)
    text = named.sub(lambda match: match["head"] + versions.new, text)
    locked = re.compile(rf'(?mi)^(?P<head>name = "{NAME}"\r?\nversion = ")' + re.escape(versions.old) + '"')  # #129: the entry of a uv.lock
    text = locked.sub(lambda match: f'{match["head"]}{versions.new}"', text)
    cloned = re.compile(rf"(?P<head>{REF_PREFIX})v{old}")
    return LOGICAL_LINE.sub(lambda line: clone_refs(line[0], cloned, versions), text)


def clone_refs(line: str, cloned: re.Pattern[str], versions: Versions) -> str:
    """The tag of a clone, a ref or a release link, in a command or a URL that names the ontology's repository."""
    if not REPOSITORY.search(line):
        return line
    return cloned.sub(lambda match: f"{match['head']}v{versions.new}", line)


# --- #129: the wheel tracked in git -------------------------------------------------------------------------------


def image_wheel(wheels_dir: Path, version: str, tags: str | None = None) -> Path:
    """The wheel of `version` in the image's /wheels: the one with the same tags as the old, else the only one."""
    found = [path for path in sorted(wheels_dir.glob("platform_ontology-*.whl")) if wheel_parts(path.name, version) is not None]
    same = [path for path in found if tags is not None and wheel_parts(path.name, version) == tags]
    if len(same or found) != 1:
        raise oc.InputError("a imagem nova não traz exatamente uma wheel da ontologia dessa versão em /wheels", f"{version} ({len(same or found)})")
    return (same or found)[0]


def wheel_parts(name: str, version: str) -> str | None:
    """The tags of a wheel file name of the ontology at `version`, or None."""
    match = WHEEL.fullmatch(name)
    return match["tags"] if match and match["version"] == version else None


def tracked_wheels(names: Sequence[str], version: str) -> list[str]:
    return [name for name in names if wheel_parts(name, version) is not None]


def swap_tracked(root: Path, names: Sequence[str], versions: Versions, wheels_dir: Path) -> list[str]:
    """#129/AC-2: each tracked wheel of the old version leaves, the image's takes its folder, and its sha256 follows.

    The new file is only written once every old one has its replacement in hand, so a failure changes nothing.
    Returns the paths touched: the wheels and the text files that held the old hash.
    """
    old = tracked_wheels(names, versions.old)
    pairs = [(name, image_wheel(wheels_dir, versions.new, wheel_parts(name, versions.old))) for name in old]
    hashes = {sha256(root / name): sha256(source) for name, source in pairs}
    changed: list[str] = []
    for name, source in pairs:
        target = (root / name).with_name(source.name)
        shutil.copyfile(source, target)
        (root / name).unlink()
        changed += [name, target.relative_to(root).as_posix()]
    return changed + replace_in_files(root, names, hashes)


def replace_in_files(root: Path, names: Sequence[str], replacements: Mapping[str, str]) -> list[str]:
    """Each key becomes its value in the text files among `names`. Returns the files changed."""
    changed = []
    for name in names:
        text = read_text(root / name)
        if text is None or not any(key in text for key in replacements):
            continue
        updated = text
        for old, new in replacements.items():
            updated = updated.replace(old, new)
        with (root / name).open("w", encoding="utf-8", newline="") as handle:
            handle.write(updated)
        changed.append(name)
    return changed


def replacement_wheels(root: Path, deleted: Sequence[str], version: str, tracked: Collection[str]) -> list[str]:
    """The untracked wheels of `version` sitting where a tracked wheel of the ontology was deleted: what takes its place."""
    folders = sorted({posixpath.dirname(name) for name in deleted if WHEEL.fullmatch(name)})
    found = []
    for folder in folders:
        for path in sorted((root / folder).glob("platform_ontology-*.whl")):
            name = posixpath.join(folder, path.name) if folder else path.name
            if wheel_parts(path.name, version) is not None and name not in tracked and path.is_file() and not path.is_symlink():
                found.append(name)
    return found


def allowed_replacements(created: Mapping[str, str], deleted: Collection[str]) -> set[str]:
    """#129/AC-2 and AC-4: the created paths `open-pr` accepts although the commit does not track them.

    A created file qualifies when it is a regular wheel of the ontology (mode 100644) and the patch deletes a wheel of
    the ontology in the same folder; a folder takes no more new wheels than it loses: one out, one in.
    """
    lost: dict[str, int] = {}
    for name in deleted:
        if WHEEL.fullmatch(name):
            lost[posixpath.dirname(name)] = lost.get(posixpath.dirname(name), 0) + 1
    gained: dict[str, list[str]] = {}
    for name, mode in created.items():
        if mode == REPLACEMENT_MODE and WHEEL.fullmatch(name):
            gained.setdefault(posixpath.dirname(name), []).append(name)
    return {name for folder, names in gained.items() if len(names) <= lost.get(folder, 0) for name in names}


# --- #129: the lock -----------------------------------------------------------------------------------------------


def lock_targets(root: Path, names: Sequence[str]) -> list[LockTarget]:
    """#129/AC-1: the `uv.lock` files among `names` that name the ontology by the path of a wheel."""
    targets = []
    for name in names:
        if posixpath.basename(name) != LOCK_NAME:
            continue
        for path in locked_paths(read_text(root / name) or ""):
            targets.append(LockTarget(name, inside(posixpath.join(posixpath.dirname(name), path))))
    return targets


def locked_paths(lock: str) -> list[str]:
    """The `source = { path = ... }` of each `platform-ontology` package of a lock."""
    paths = []
    for block in PACKAGE_BLOCK.findall(lock):
        name, path = BLOCK_NAME.search(block), BLOCK_PATH.search(block)
        if name and path and re.sub(r"[-_.]+", "-", name[1]).lower() == PACKAGE:
            paths.append(path[1])
    return paths


def inside(path: str) -> str:
    """A path of a lock, normalized, if it stays in the checkout and out of .git."""
    name = posixpath.normpath(path)
    if posixpath.isabs(name) or name == ".." or name.startswith("../") or name.split("/")[0] == ".git":
        raise oc.InputError("o uv.lock aponta a wheel para fora do checkout", path)
    return name


def place_lock_wheels(root: Path, targets: Sequence[LockTarget], versions: Versions, wheels_dir: Path) -> list[str]:
    """#129/AC-1: the wheel of the new image where the lock points, when nothing is there (untracked: it stays out of the commit)."""
    placed = []
    for target in targets:
        destination = root / target.wheel
        if destination.is_symlink() or not destination.parent.resolve().is_relative_to(root.resolve()):
            raise oc.InputError("o uv.lock aponta a wheel para fora do checkout", target.wheel)
        if destination.exists():
            continue
        source = image_wheel(wheels_dir, versions.new, wheel_parts(posixpath.basename(target.wheel), versions.new))
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        placed.append(target.wheel)
    return placed


def run_uv_lock(root: Path, targets: Sequence[LockTarget], environ: Mapping[str, str]) -> list[str]:
    """#129/AC-1: `uv lock --upgrade-package platform-ontology` beside each lock, so uv reads the new wheel and writes the entry.

    Editing the entry by hand would keep the hash and the dependencies of the old wheel: `uv lock --check` passes with them.
    """
    done = []
    for lock in sorted({target.lock for target in targets}):
        folder = root / posixpath.dirname(lock)
        try:
            result = subprocess.run(["uv", "lock", "--upgrade-package", PACKAGE], cwd=folder, env=dict(environ), capture_output=True, text=True)
        except OSError:
            raise oc.InputError("não consegui rodar o uv (ele está no PATH?)", lock) from None
        if result.returncode != 0:
            raise oc.InputError("o uv lock falhou", f"{lock}: {result.stderr.strip()[-400:]}")
        done.append(lock)
    return done
