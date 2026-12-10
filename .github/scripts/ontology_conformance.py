#!/usr/bin/env python3
"""Checks that a component builds from the platform-ontology (barte-ai-services/.github#79, plan #80).

Stdlib only: ontology-conformance.yml runs this script, and the barte-forge hook reads the same cases.

    ontology_conformance.py image --version-file F     print the image of version.yml; it must end in @sha256:<64 hex>
    ontology_conformance.py index --ontology DIR --image IMAGE [--output FILE]
                                                       the index of the /ontology folder of the pinned image
    ontology_conformance.py diff (--diff FILE | --base SHA --head SHA [--surfaces-from-base] | --case DIR)
                                 [--root DIR] [--dir .ontology] [--generated-index FILE] [--summary FILE]
                                                       the frozen and derived rules on the added lines, and the index
    ontology_conformance.py lag --version-file F (--tags-file FILE [--dates-file FILE] | REGISTRY_TOKEN in the environment)
                                [--summary FILE]       the pinned version against the releases of the image: refused when the oldest
                                                       release it has not adopted came out more than `max_lag_hours` ago (#139)

The contract is the `.ontology/` folder of the component: version.yml, index.json and surfaces.yml. The registry
token travels in the environment (REGISTRY_TOKEN), never in argv, and only to ghcr.io.

Exit codes: 0 conforms, 1 a refusal, 2 usage or a bad input.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import difflib
import fnmatch
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# reason: JSON read from the caller's files and the registry, untyped by design (#80)
Json = dict[str, Any]
Lines = list[tuple[int, str]]

IMAGE_PATTERN = re.compile(r"([^/\s]+)/([^\s:@]+):([^\s@]+)@(sha256:[0-9a-f]{64})")
SEMVER_PATTERN = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
REFERENCE_PATTERN = re.compile(r"""(?:x-ontology|ontology)"?\s*:\s*"?([a-z0-9_-]+\.[a-z0-9_-]+)""")
HUNK_PATTERN = re.compile(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
KEY_PATTERN = re.compile(r"""([\w./@-]+|'[^']*'|"[^"]*"):(?:\s+(.*))?""")
DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
FRACTION_PATTERN = re.compile(r"(\.\d{6})\d+")
SHA_PATTERN = re.compile(r"[0-9a-f]{40,64}")
INTEGER_PATTERN = re.compile(r"-?\d+")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
WINDOW = 5
DEFAULT_LAG_HOURS = 24
MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    )
)
REGISTRY = "ghcr.io"
REPOSITORY = "barte-ai-services/platform-ontology"
INSTALL_MESSAGE = (
    "Este repositório não tem {dir}/surfaces.yml. Instale o contrato {dir}/: crie {dir}/version.yml "
    "(a imagem do platform-ontology fixada por digest e o max_lag), {dir}/index.json (o índice gerado dessa imagem) "
    "e {dir}/surfaces.yml (as superfícies do componente que derivam da ontologia). "
    "O passo a passo está em docs/ontology-conformance.md do barte-ai-services/.github."
)


class InputError(Exception):
    """A bad input: exit 2. `kind` is the condition, `value` the offender."""

    def __init__(self, kind: str, value: object = "") -> None:
        super().__init__(kind)
        self.kind = kind
        self.value = value

    def annotation(self) -> str:
        """The workflow command for the log: `!r` escapes line breaks, so the value cannot start another command."""
        return f"::error::{self.kind}: {self.value!r}"


@dataclass(frozen=True)
class Refusal:
    file: str
    line: int
    surface: str
    instead: str
    why: str
    message: str


@dataclass(frozen=True)
class Site:
    """A line of a file."""

    file: str
    line: int


@dataclass(frozen=True)
class Surface:
    name: str
    kind: str
    paths: tuple[str, ...]
    concept: re.Pattern[str]
    instead: str
    why: str


@dataclass(frozen=True)
class Pin:
    """`max_lag_hours` is None only when the file has `max_lag` and no `max_lag_hours`: the count of versions of #80."""

    image: str
    max_lag: int
    max_lag_hours: int | None = DEFAULT_LAG_HOURS


@dataclass(frozen=True)
class ImageRef:
    registry: str
    repository: str
    tag: str
    digest: str


def strip_comment(line: str) -> str:
    """Cut a `#` that starts a comment: outside quotes, at the start or after a space."""
    quote = ""
    for position, char in enumerate(line):
        before = line[position - 1] if position else " "
        if quote:
            if char == quote and not (quote == '"' and before == "\\"):
                quote = ""
        elif char in "'\"" and before in " \t[,":
            quote = char
        elif char == "#" and before in " \t":
            return line[:position].rstrip()
    return line.rstrip()


def split_flow(body: str) -> list[str]:
    items: list[str] = []
    current = ""
    quote = ""
    for position, char in enumerate(body):
        before = body[position - 1] if position else " "
        if quote:
            quote = "" if char == quote and not (quote == '"' and before == "\\") else quote
        elif char in "'\"" and before in " \t[,":
            quote = char
        elif char == ",":
            items.append(current)
            current = ""
            continue
        current += char
    if current.strip():
        items.append(current)
    return items


def parse_scalar(raw: str) -> Any:  # reason: a scalar is a str, int, bool, None or a list of them (#80)
    text = raw.strip()
    if not text:
        return None
    if text.startswith("'") and text.endswith("'") and len(text) >= 2:
        return text[1:-1].replace("''", "'")
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        return text[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if text.startswith("["):
        if not text.endswith("]"):
            raise InputError("lista em linha sem o `]` final", text)
        return [parse_scalar(item) for item in split_flow(text[1:-1])]
    if text in ("true", "false"):
        return text == "true"
    return int(text) if INTEGER_PATTERN.fullmatch(text) else text


def significant_lines(text: str) -> Lines:
    lines: Lines = []
    for raw in text.splitlines():
        content = strip_comment(raw)
        if content.strip():
            lines.append((len(content) - len(content.lstrip(" ")), content.strip()))
    return lines


def is_item(content: str) -> bool:
    return content == "-" or content.startswith("- ")


class YamlReader:
    """Reads the lines of the contract's YAML subset, one node at a time, from `position`."""

    def __init__(self, lines: Lines) -> None:
        self.lines = lines
        self.position = 0

    def indent(self) -> int | None:
        return self.lines[self.position][0] if self.position < len(self.lines) else None

    def content(self) -> str:
        return self.lines[self.position][1] if self.position < len(self.lines) else ""

    def node(self, indent: int) -> Any:  # reason: the parsed YAML is any JSON-like value (#80)
        if self.indent() != indent:
            raise InputError("recuo fora do subconjunto de YAML do contrato", self.content())
        return self.sequence(indent) if is_item(self.content()) else self.mapping(indent)

    def child(self, indent: int) -> Any:  # reason: the parsed YAML is any JSON-like value (#80)
        """The value under a `key:` or a bare `-`, or None when nothing is nested under it."""
        deeper = self.indent()
        if deeper is not None and (deeper > indent or (deeper == indent and is_item(self.content()))):
            return self.node(deeper)
        return None

    def mapping(self, indent: int) -> Json:
        result: Json = {}
        while self.indent() == indent and not is_item(self.content()):
            match = KEY_PATTERN.fullmatch(self.content())
            if match is None:
                raise InputError("linha fora do subconjunto de YAML do contrato", self.content())
            self.position += 1
            rest = match.group(2) or ""
            result[parse_scalar(match.group(1))] = parse_scalar(rest) if rest.strip() else self.child(indent)
        return result

    def sequence(self, indent: int) -> list[Any]:  # reason: the items are any JSON-like value (#80)
        result: list[Any] = []
        while self.indent() == indent and is_item(self.content()):
            content = self.content()
            rest = content[1:].lstrip()
            if not rest:
                self.position += 1
                result.append(self.child(indent))
            elif KEY_PATTERN.fullmatch(rest):
                self.lines[self.position] = (indent + len(content) - len(rest), rest)
                result.append(self.mapping(self.lines[self.position][0]))
            else:
                self.position += 1
                result.append(parse_scalar(rest))
        return result


def parse_yaml(text: str) -> Any:  # reason: the document is any JSON-like value; the callers narrow it (#80)
    lines = significant_lines(text)
    if not lines:
        return {}
    reader = YamlReader(lines)
    value = reader.node(lines[0][0])
    if reader.position < len(lines):
        raise InputError("linha fora do subconjunto de YAML do contrato", reader.content())
    return value


def read_version(text: str) -> Pin:
    data = parse_yaml(text)
    image = data.get("image") if isinstance(data, dict) else None
    fields = data if isinstance(data, dict) else {}
    lag = fields.get("max_lag", 0)
    if not isinstance(image, str) or not image:
        raise InputError("version.yml precisa de `image:`", image)
    if not is_count(lag):
        raise InputError("`max_lag` do version.yml deve ser um inteiro maior ou igual a 0", lag)
    return Pin(image, lag, lag_window(fields))


def is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def lag_window(fields: Json) -> int | None:
    """#139: the time window wins over `max_lag` when both are present; `max_lag` alone keeps counting versions."""
    if "max_lag_hours" not in fields:
        return None if "max_lag" in fields else DEFAULT_LAG_HOURS
    hours = fields["max_lag_hours"]
    if not is_count(hours):
        raise InputError("`max_lag_hours` do version.yml deve ser um inteiro maior ou igual a 0", hours)
    return int(hours)


def parse_image(image: str) -> ImageRef:
    match = IMAGE_PATTERN.fullmatch(image)
    if match is None:
        raise InputError("a imagem deve ser ghcr.io/<org>/<nome>:<versão>@sha256:<64 hexadecimais>, com o digest", image)
    if match.group(1) != REGISTRY:
        raise InputError(f"a imagem deve estar no {REGISTRY}, o único registro que recebe o token", image)
    if f"{match.group(1)}/{match.group(2)}" != f"{REGISTRY}/{REPOSITORY}":
        raise InputError(f"a imagem deve ser {REGISTRY}/{REPOSITORY}, a única que recebe o token", image)
    return ImageRef(match.group(1), match.group(2), match.group(3), match.group(4))


def read_surface(entry: Any) -> Surface:  # reason: an entry of the caller's YAML, narrowed below (#80)
    if not isinstance(entry, dict):
        raise InputError("cada superfície do surfaces.yml é um mapa", entry)
    name, kind, concept = entry.get("name"), entry.get("kind"), entry.get("concept")
    paths = entry.get("paths")
    paths = [paths] if isinstance(paths, str) else paths
    if not isinstance(name, str) or not isinstance(concept, str) or not isinstance(paths, list) or not paths:
        raise InputError("a superfície precisa de name, paths e concept", name)
    if kind not in ("frozen", "derived"):
        raise InputError("o kind da superfície é frozen ou derived", kind)
    instead = entry.get("instead") or ""
    if kind == "frozen" and not instead:
        raise InputError("a superfície frozen precisa de `instead`", name)
    try:
        pattern = re.compile(concept)
    except re.error:
        raise InputError("o concept da superfície não é uma regex válida", concept) from None
    return Surface(name, kind, tuple(str(path) for path in paths), pattern, str(instead), str(entry.get("why") or ""))


def read_surfaces(text: str) -> list[Surface]:
    data = parse_yaml(text)
    entries = data.get("surfaces") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise InputError("surfaces.yml precisa de `surfaces:` com uma lista", entries)
    return [read_surface(entry) for entry in entries]


def object_names(text: str) -> list[str]:
    """The keys of `spec.objects`, read line by line: the ontology YAML is richer than the contract's subset."""
    names: list[str] = []
    in_spec, objects_indent, key_indent = False, -1, -1
    for indent, content in significant_lines(text):
        if indent == 0:
            in_spec = content == "spec:"
            objects_indent = -1
        elif in_spec and objects_indent < 0 and content == "objects:":
            objects_indent, key_indent = indent, -1
        elif objects_indent >= 0 and indent <= objects_indent:
            objects_indent = -1
        elif objects_indent >= 0:
            key_indent = indent if key_indent < 0 else key_indent
            match = KEY_PATTERN.fullmatch(content)
            if indent == key_indent and match is not None:
                names.append(str(parse_scalar(match.group(1))))
    return names


def generate_index(ontology: Path, image: str) -> Json:
    ref = parse_image(image)
    objects: list[str] = []
    connectors: list[str] = []
    clades: list[str] = []
    for layer in sorted(path for path in ontology.iterdir() if path.is_dir()):
        clades += [] if layer.name == "core" else [layer.name]
        for file in sorted(layer.glob("*.yaml")):
            objects += [f"{layer.name}.{name}" for name in object_names(file.read_text(encoding="utf-8"))]
        connectors += [f"{layer.name}.{file.stem}" for file in sorted((layer / "connectors").glob("*.yaml"))]
    return {"version": ref.tag, "digest": ref.digest, "objects": sorted(objects), "connectors": sorted(connectors), "clades": sorted(clades)}


def dump_index(index: Json) -> str:
    return json.dumps(index, indent=2, ensure_ascii=False) + "\n"


def index_difference(committed: Json, generated: Json) -> str:
    parts: list[str] = []
    for key in generated:
        if committed.get(key) == generated[key]:
            continue
        if isinstance(generated[key], list) and isinstance(committed.get(key), list):
            missing = sorted(set(generated[key]) - set(committed[key]))
            extra = sorted(set(committed[key]) - set(generated[key]))
            parts.append(f"{key}: faltam {missing}, sobram {extra}")
        else:
            parts.append(f"{key}: {committed.get(key)!r} no arquivo, {generated[key]!r} na imagem")
    return "; ".join(parts)


def index_refusal(directory: str, text: str | None, generated: Json) -> Refusal | None:
    file = f"{directory}/index.json"
    try:
        committed = None if text is None else json.loads(text)
    except ValueError:
        committed = None
    if committed is None or not isinstance(committed, dict):
        reason = "não existe ou não é um JSON de objeto"
    else:
        reason = index_difference(committed, generated)
    if not reason:
        return None
    message = (
        f"{file} não bate com o índice gerado da imagem fixada ({reason}). "
        f"Gere de novo com `ontology_conformance.py index` a partir da imagem do version.yml e commite o arquivo."
    )
    return Refusal(file, 0, "index", "gerar o índice de novo da imagem fixada", "o índice precisa ser o da imagem fixada", message)


C_ESCAPES = {"n": 10, "t": 9, "r": 13, "a": 7, "b": 8, "f": 12, "v": 11, '"': 34, "\\": 92}
OCTAL_PATTERN = re.compile(r"[0-7]{3}")


def unquote_path(target: str) -> str:
    """A header path as git writes it: a C-quoted `"b/..."` (non-ASCII, quote, backslash) is decoded, any other is kept."""
    if len(target) < 2 or not (target.startswith('"') and target.endswith('"')):
        return target
    body, out, i = target[1:-1], bytearray(), 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out += char.encode("utf-8")
            i += 1
        elif OCTAL_PATTERN.fullmatch(body[i + 1 : i + 4]):
            out.append(int(body[i + 1 : i + 4], 8) & 0xFF)
            i += 4
        else:
            escaped = body[i + 1 : i + 2]
            out += bytes([C_ESCAPES[escaped]]) if escaped in C_ESCAPES else (char + escaped).encode("utf-8")
            i += 2
    return out.decode("utf-8", errors="replace")


class DiffWalk:
    """Where a unified diff is: the file, and what is left of the hunk, in the old and in the new file."""

    def __init__(self) -> None:
        self.added: dict[str, Lines] = {}
        self.path: str | None = None
        self.old_left = 0
        self.new_left = 0
        self.new_line = 0

    def in_hunk(self, raw: str) -> bool:
        return (self.old_left > 0 or self.new_left > 0) and raw[:1] in ("", " ", "+", "-", "\\")

    def hunk_line(self, raw: str) -> None:
        tag = raw[:1]
        if tag == "-":
            self.old_left -= 1
            return
        if tag == "+" and self.path is not None:
            self.added.setdefault(self.path, []).append((self.new_line, raw[1:]))
        if tag in ("", " ", "+"):
            self.old_left -= tag != "+"
            self.new_left -= 1
            self.new_line += 1

    def header(self, raw: str) -> None:
        self.old_left = self.new_left = 0
        if raw.startswith("+++ "):
            target = unquote_path(raw[4:].split("\t")[0])
            self.path = None if target == "/dev/null" else target.removeprefix("b/")
        elif (hunk := HUNK_PATTERN.match(raw)) is not None:
            self.old_left = int(hunk.group(1) or 1)
            self.new_line = int(hunk.group(2))
            self.new_left = int(hunk.group(3) or 1)


def added_lines(diff: str) -> dict[str, Lines]:
    """The added lines of a unified diff, with the line number they have in the new file."""
    walk = DiffWalk()
    for raw in diff.splitlines():
        if walk.in_hunk(raw):
            walk.hunk_line(raw)
        else:
            walk.header(raw)
    return walk.added


def case_diff(case: Path) -> str:
    """The unified diff of a case: its `before/` tree turned into its `after/` tree."""
    chunks: list[str] = []
    after = case / "after"
    for file in sorted(path for path in after.rglob("*") if path.is_file()):
        relative = file.relative_to(after).as_posix()
        old_file = case / "before" / relative
        old = old_file.read_text(encoding="utf-8").splitlines() if old_file.exists() else []
        new = file.read_text(encoding="utf-8").splitlines()
        chunks += list(difflib.unified_diff(old, new, f"a/{relative}", f"b/{relative}", n=0, lineterm=""))
    return "\n".join(chunks) + "\n"


def default_git(args: list[str], cwd: Path) -> str:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, encoding="utf-8", errors="replace", check=False)  # noqa: S603, S607
    if done.returncode != 0:
        first_line = (done.stderr.strip().splitlines() or [""])[0]
        raise InputError("o git falhou", f"{done.returncode}: {first_line}")
    return done.stdout


def git_diff(base: str, head: str, cwd: Path, runner: Callable[[list[str], Path], str] = default_git) -> str:
    """The diff of the pull request: merge base to head. A push that creates a branch has an all-zero base."""
    for sha in (base, head):
        if not SHA_PATTERN.fullmatch(sha) and set(sha) != {"0"}:
            raise InputError("base e head devem ser SHAs de commit", sha)
    zero = set(base) == {"0"}
    span = f"{EMPTY_TREE}..{head}" if zero else f"{base}...{head}"
    return runner(["-c", "core.quotePath=false", "diff", "--unified=0", "--no-color", "--no-ext-diff", span], cwd)


def frozen_refusal(surface: Surface, file: str, line: int) -> Refusal:
    message = (
        f"{file}:{line} superfície {surface.name} é v0 e não ganha conceito novo. Faça em {surface.instead}. "
        f"Motivo: {surface.why}. Se o conceito não existe na ontologia, ele nasce primeiro no "
        "barte-ai-services/platform-ontology (skill extending-the-ontology)."
    )
    return Refusal(file, line, surface.name, surface.instead, surface.why, message)


def derived_refusal(surface: Surface, site: Site, found: list[str], index: Json) -> Refusal | None:
    file, line = site.file, site.line
    known = set(index.get("objects", [])) | set(index.get("connectors", []))
    unknown = [name for name in found if name not in known]
    where = f"{file}:{line} superfície {surface.name} deriva da ontologia"
    instead = surface.instead or "referenciar um objeto do índice com x-ontology"
    if not found:
        message = f"{where}, e o conceito precisa de uma referência `x-ontology: <camada>.<objeto>` (ou `ontology:`) em até {WINDOW} linhas. Falta a referência."
        return Refusal(file, line, surface.name, instead, "falta a referência x-ontology", message)
    if unknown:
        names = ", ".join(dict.fromkeys(unknown))
        message = (
            f"{where}, e o objeto {names} não existe no índice da versão {index.get('version')} fixada. "
            "Use um objeto de `objects` ou `connectors` do índice, ou crie o conceito primeiro no "
            "barte-ai-services/platform-ontology (skill extending-the-ontology)."
        )
        return Refusal(file, line, surface.name, instead, f"objeto {names} ausente do índice", message)
    return None


def new_content(root: Path, file: str) -> list[str]:
    target = (root / file).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        return []
    return target.read_text(encoding="utf-8", errors="replace").splitlines()


def references_near(content: list[str], line: int) -> list[str]:
    window = content[max(0, line - 1 - WINDOW) : line + WINDOW]
    return [name for text in window for name in REFERENCE_PATTERN.findall(text)]


def check_file(surfaces: Sequence[Surface], file: str, lines: Lines, context: tuple[Json, Path]) -> list[Refusal]:
    index, root = context
    refusals: list[Refusal] = []
    content: list[str] | None = None
    matching = [surface for surface in surfaces if any(fnmatch.fnmatchcase(file, pattern) for pattern in surface.paths)]
    for surface, (number, text) in ((surface, line) for surface in matching for line in lines):
        if not surface.concept.search(text):
            continue
        if surface.kind == "frozen":
            refusals.append(frozen_refusal(surface, file, number))
            continue
        content = new_content(root, file) if content is None else content
        refusal = derived_refusal(surface, Site(file, number), references_near(content, number), index)
        refusals += [refusal] if refusal else []
    return refusals


def check_diff(surfaces: Sequence[Surface], diff: str, index: Json, root: Path) -> list[Refusal]:
    """The frozen and derived rules on the added lines of `diff`; the new content is read from `root`."""
    return [
        refusal
        for file, lines in added_lines(diff).items()
        for refusal in check_file(surfaces, file, lines, (index, root))
    ]


def check_case(case: Path) -> list[Refusal]:
    surfaces = read_surfaces((case / "surfaces.yml").read_text(encoding="utf-8"))
    index = json.loads((case / "index.json").read_text(encoding="utf-8"))
    return check_diff(surfaces, case_diff(case), index, case / "after")


def semver(tag: str) -> tuple[int, int, int] | None:
    match = SEMVER_PATTERN.fullmatch(tag)
    return None if match is None else (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def latest_version(tags: Sequence[str]) -> tuple[int, int, int] | None:
    versions = [version for tag in tags if (version := semver(tag)) is not None]
    return max(versions) if versions else None


def lag_versions(pinned: str, tags: Sequence[str]) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    latest = latest_version(tags)
    current = semver(pinned)
    if latest is None:
        raise InputError("a imagem não tem nenhuma tag semver publicada", len(tags))
    if current is None:
        raise InputError("a versão fixada não é semver", pinned)
    return current, latest


def major_problem(pinned: str, latest: tuple[int, int, int]) -> str:
    newest = ".".join(map(str, latest))
    return f"a versão fixada {pinned} está numa major diferente da última publicada ({newest}). Suba a versão e o digest em .ontology/version.yml."


def lag_problem(pinned: str, tags: Sequence[str], max_lag: int) -> str | None:
    """The count of versions: what a version.yml with `max_lag` and no `max_lag_hours` still gets (#139/AC-2)."""
    current, latest = lag_versions(pinned, tags)
    if current[0] != latest[0]:
        return major_problem(pinned, latest)
    behind = latest[1] - current[1]
    if behind > max_lag:
        return (
            f"a versão fixada {pinned} está {behind} versões minor atrás da última publicada ({'.'.join(map(str, latest))}), "
            f"e o máximo aceito (max_lag) é {max_lag}. Suba a versão e o digest em .ontology/version.yml."
        )
    return None


def oldest_missing(current: tuple[int, int, int], tags: Sequence[str]) -> str | None:
    """The tag of the oldest release newer than the pin. The semver order is the release order, so no date is read to sort."""
    newer = {version: tag for tag in sorted(tags, reverse=True) if (version := semver(tag)) is not None and version > current}
    return newer[min(newer)] if newer else None


def format_age(age: timedelta) -> str:
    """The age in hours and minutes, rounded up to the minute, so an age past the window never prints as the window (#145)."""
    minutes = -(-age // timedelta(minutes=1))
    hours, rest = divmod(minutes, 60)
    return " ".join(part for part in (f"{hours} h" if hours else "", f"{rest} min" if rest or not hours else "") if part)


def time_lag_problem(pinned: str, tags: Sequence[str], window_hours: int, age_of: Callable[[str], timedelta]) -> str | None:
    """The time since the oldest release the pin has not adopted (#139/AC-1); the date of that one tag is the only one read."""
    current, latest = lag_versions(pinned, tags)
    if current[0] != latest[0]:
        return major_problem(pinned, latest)
    oldest = oldest_missing(current, tags)
    if oldest is None:
        return None
    age = age_of(oldest)
    if age <= timedelta(hours=window_hours):
        return None
    return (
        f"a versão fixada {pinned} está atrás da release {oldest}, a mais antiga que ela ainda não adotou, "
        f"publicada há {format_age(age)}, e a janela aceita (max_lag_hours) é {window_hours} h. "
        "Suba a versão e o digest em .ontology/version.yml."
    )


def next_link(link: str) -> str | None:
    match = re.search(r'<(/v2/[^>]+)>;\s*rel="next"', link or "")
    return f"https://{REGISTRY}{match.group(1)}" if match else None


def authorized(url: str, credential: str) -> urllib.request.Request:
    """A request whose Authorization header urllib's redirect handler does not copy to another host."""
    request = urllib.request.Request(url)
    request.add_unredirected_header("Authorization", credential)
    return request


@contextlib.contextmanager
def registry_errors(ref: ImageRef, what: str) -> Iterator[None]:
    """A failure of the registry says the HTTP code or the exception class, never the body or the text."""
    try:
        yield
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        cause = error.code if isinstance(error, urllib.error.HTTPError) else type(error).__name__
        raise InputError(what, f"{ref.repository} ({cause})") from None


# reason: the opener is urllib's `urlopen` or a test fake; both are called with a Request and return a context manager (#80)
def registry_bearer(ref: ImageRef, token: str, user: str, opener: Callable[[Any], Any]) -> str:
    """The job token exchanged, by Basic auth and never in a URL, for the bearer token that pulls the image (#80)."""
    scope = urllib.parse.quote(f"repository:{ref.repository}:pull", safe=":/")
    basic = base64.b64encode(f"{user}:{token}".encode()).decode()
    with registry_errors(ref, "não consegui entrar no ghcr.io"):
        with opener(authorized(f"https://{REGISTRY}/token?service={REGISTRY}&scope={scope}", f"Basic {basic}")) as response:
            return str(json.loads(response.read())["token"])


# reason: same seam as `registry_bearer`'s opener (#80)
def fetch_tags(ref: ImageRef, token: str, user: str, opener: Callable[[Any], Any]) -> list[str]:
    """The tags of the image in ghcr.io."""
    with registry_errors(ref, "não consegui listar as tags da imagem no ghcr.io"):
        bearer = registry_bearer(ref, token, user, opener)
        tags: list[str] = []
        url: str | None = f"https://{REGISTRY}/v2/{ref.repository}/tags/list?n=1000"
        for _ in range(20):
            if url is None:
                break
            with opener(authorized(url, f"Bearer {bearer}")) as response:
                tags += json.loads(response.read()).get("tags") or []
                url = next_link(response.headers.get("Link", ""))
        return tags


# reason: same seam as `registry_bearer`'s opener (#139)
def registry_json(url: str, bearer: str, opener: Callable[[Any], Any]) -> Json:
    request = authorized(url, f"Bearer {bearer}")
    request.add_header("Accept", MANIFEST_ACCEPT)
    with opener(request) as response:
        document = json.loads(response.read())
    if not isinstance(document, dict):
        raise TypeError("not an object")
    return document


def checked_digest(value: object) -> str:
    if not isinstance(value, str) or DIGEST_PATTERN.fullmatch(value) is None:
        raise ValueError("not a sha256 digest")
    return value


# reason: same seam as `registry_bearer`'s opener (#139)
def fetch_created(ref: ImageRef, tag: str, bearer: str, opener: Callable[[Any], Any]) -> datetime:
    """The date a release came out: the `created` of the config of its image in ghcr.io.

    (#139/AC-3) It is the source the check already trusts: the same registry, the same job token read-only for packages,
    the same image it pins by digest, so no secret is added. The GitHub release `published_at` would need a read token on
    the platform-ontology repository, which the caller's job token does not have. The tag is a semver, so it is safe in
    the URL; the digests that come from the registry are checked before they are.
    """
    base = f"https://{REGISTRY}/v2/{ref.repository}"
    with registry_errors(ref, f"não consegui ler a data de publicação da release {tag} no ghcr.io"):
        manifest = registry_json(f"{base}/manifests/{tag}", bearer, opener)
        if "manifests" in manifest:
            manifest = registry_json(f"{base}/manifests/{checked_digest(manifest['manifests'][0]['digest'])}", bearer, opener)
        config = registry_json(f"{base}/blobs/{checked_digest(manifest['config']['digest'])}", bearer, opener)
        created = config["created"]
    return parse_created(created, tag)


def zulu(text: str) -> str:
    """`Z` for UTC, which `fromisoformat` reads only from Python 3.11 on."""
    return text[:-1] + "+00:00" if text.endswith("Z") else text


def parse_created(value: object, tag: str) -> datetime:
    try:
        stamp = datetime.fromisoformat(zulu(FRACTION_PATTERN.sub(r"\1", value))) if isinstance(value, str) else None
    except ValueError:
        stamp = None
    if stamp is None:
        raise InputError(f"a imagem da release {tag} não tem uma data `created` válida", tag)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


# reason: same seam as `fetch_tags`'s opener (#80)
def registry_opener(request: Any) -> Any:
    return urllib.request.urlopen(request, timeout=30)  # noqa: S310  (https to ghcr.io only)


def escape(text: object) -> str:
    """A table cell: the content comes from the caller's files, so no pipe, line break or tag survives."""
    out = str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return out.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def summary_table(refusals: Sequence[Refusal]) -> str:
    rows = ["| Arquivo | Linha | Superfície | Faça em | Motivo |", "|---|---|---|---|---|"]
    rows += [
        f"| {escape(item.file)} | {item.line} | {escape(item.surface)} | {escape(item.instead)} | {escape(item.why)} |"
        for item in refusals
    ]
    return "\n".join(rows) + "\n"


def message_list(refusals: Sequence[Refusal]) -> str:
    return "\n".join(f"- {escape(item.message).replace(chr(92) + '|', '|')}" for item in refusals) + "\n"


def append_summary(path: Path | None, text: str) -> None:
    if path is not None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def report(title: str, refusals: Sequence[Refusal], ok_text: str, summary: Path | None) -> int:
    for item in refusals:
        print("recusa:", " ".join(item.message.split()))
    if refusals:
        append_summary(summary, f"### {title}: {len(refusals)} recusa(s)\n\n{summary_table(refusals)}\n{message_list(refusals)}")
    else:
        append_summary(summary, f"### {title}\n\n{ok_text}")
    return 1 if refusals else 0


def parse_json(text: str, what: str) -> Any:  # reason: the document is any JSON value; the callers narrow it (#80)
    try:
        return json.loads(text)
    except ValueError:
        raise InputError(f"{what} não é um JSON válido", "") from None


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise InputError("não consegui ler o arquivo", str(path)) from None


def command_image(args: argparse.Namespace) -> int:
    pin = read_version(read_text(args.version_file))
    parse_image(pin.image)
    print(pin.image)
    return 0


def command_index(args: argparse.Namespace) -> int:
    text = dump_index(generate_index(args.ontology, args.image))
    if args.output is None:
        sys.stdout.write(text)
    else:
        args.output.write_text(text, encoding="utf-8")
    return 0


INSTALL_NOTICE = "Este pull request é a instalação do contrato da ontologia. A base não tem {path}, então as regras rodam sobre o arquivo do head."


def contract_surfaces(
    args: argparse.Namespace, directory: str, runner: Callable[[list[str], Path], str] = default_git
) -> tuple[str | None, bool]:
    """The surfaces.yml the rules run on, and whether this is the PR that installs it. On a pull request it is the base's, so the PR cannot loosen what it breaks (#80).

    Only when the base has none (the PR that installs the contract) is the head's file used, and then the flag is true.
    """
    path = f"{directory}/surfaces.yml"
    from_base = args.surfaces_from_base and args.base is not None and set(args.base) != {"0"}
    if from_base:
        if not SHA_PATTERN.fullmatch(args.base):
            raise InputError("base e head devem ser SHAs de commit", args.base)
        if runner(["ls-tree", "--name-only", args.base, "--", path], args.root).strip():
            return runner(["show", f"{args.base}:{path}"], args.root), False
    surfaces_file = args.root / path
    if not surfaces_file.is_file():
        return None, False
    return read_text(surfaces_file), bool(from_base)


def diff_text(args: argparse.Namespace) -> str:
    if args.diff is not None:
        return read_text(args.diff)
    return git_diff(args.base, args.head, args.root)


def command_diff(args: argparse.Namespace) -> int:
    title = "Conformidade com a ontologia"
    if args.case is not None:
        return report(title, check_case(args.case), "Nenhuma recusa: o caso respeita as superfícies da ontologia.", args.summary)
    directory = args.dir
    surfaces_text, installing = contract_surfaces(args, directory)
    if installing:
        notice = INSTALL_NOTICE.format(path=f"{directory}/surfaces.yml")
        print(notice)
        append_summary(args.summary, f"### Instalação do contrato\n\n{notice}")
    if surfaces_text is None:
        install = Refusal(f"{directory}/surfaces.yml", 0, "-", "instalar o contrato", "sem surfaces.yml", INSTALL_MESSAGE.format(dir=directory))
        return report(title, [install], "", args.summary)
    index_file = args.root / directory / "index.json"
    committed = read_text(index_file) if index_file.is_file() else None
    refusals: list[Refusal] = []
    index: Json = {}
    if committed and committed.lstrip().startswith("{"):
        index = parse_json(committed, f"{directory}/index.json")
    if args.generated_index is not None:
        generated = parse_json(read_text(args.generated_index), "o índice gerado")
        stale = index_refusal(directory, committed, generated)
        refusals += [stale] if stale else []
        index = generated
    refusals += check_diff(read_surfaces(surfaces_text), diff_text(args), index, args.root)
    return report(title, refusals, "Nenhuma recusa: as linhas adicionadas respeitam as superfícies da ontologia.", args.summary)


def lag_sources(args: argparse.Namespace, ref: ImageRef) -> tuple[list[str], Callable[[str], datetime]]:
    """The tags and the date of a tag: from the injected files in a test, from ghcr.io with the job token otherwise."""
    if args.tags_file is not None:
        dates = parse_json(read_text(args.dates_file), "as datas das releases") if args.dates_file else {}
        return parse_json(read_text(args.tags_file), "a lista de tags"), lambda tag: injected_date(dates, tag)
    token = os.environ.get("REGISTRY_TOKEN", "")
    if not token:
        raise InputError("a variável REGISTRY_TOKEN não está definida", "")
    user = os.environ.get("GITHUB_ACTOR", "github-actions")
    tags = fetch_tags(ref, token, user, registry_opener)
    return tags, lambda tag: fetch_created(ref, tag, registry_bearer(ref, token, user, registry_opener), registry_opener)


def injected_date(dates: Json, tag: str) -> datetime:
    if tag not in dates:
        raise InputError(f"falta a data da release {tag}", tag)
    return parse_created(dates[tag], tag)


def iso_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def passing_lag_details(pinned: str, window_hours: int, oldest: str | None, measured: tuple[datetime, timedelta] | None) -> str:
    """(#145/AC-1, AC-2) What the passing time check measured: the `created` and the age of the oldest release, if there is one."""
    if oldest is None or measured is None:
        return f"A versão fixada {pinned} já é a última release publicada: nenhuma data foi lida no ghcr.io."
    created, age = measured
    return "\n".join(
        (
            f"- versão fixada: {pinned}",
            f"- release mais antiga que falta: {oldest}",
            f"- created (ghcr.io, UTC): {iso_utc(created)}",
            f"- idade: {format_age(age)}",
            f"- janela: {window_hours} h",
        )
    )


def time_lag_outcome(window: int, ref: ImageRef, tags: Sequence[str], created_of: Callable[[str], datetime]) -> tuple[str | None, str]:
    """The problem of the time window (None when it passes) and the text to log on a pass (#145)."""
    read: dict[str, datetime] = {}
    now = datetime.now(timezone.utc)

    def age_of(tag: str) -> timedelta:
        read[tag] = created_of(tag)
        return now - read[tag]

    problem = time_lag_problem(ref.tag, tags, window, age_of)
    if problem is not None:
        return problem, ""
    oldest = oldest_missing(lag_versions(ref.tag, tags)[0], tags)
    measured = None if oldest is None else (read[oldest], now - read[oldest])
    return None, passing_lag_details(ref.tag, window, oldest, measured)


def command_lag(args: argparse.Namespace) -> int:
    pin = read_version(read_text(args.version_file))
    ref = parse_image(pin.image)
    tags, created_of = lag_sources(args, ref)
    details = ""
    if pin.max_lag_hours is None:
        problem = lag_problem(ref.tag, tags, pin.max_lag)
        accepted = f"max_lag {pin.max_lag}"
    else:
        problem, details = time_lag_outcome(pin.max_lag_hours, ref, tags, created_of)
        accepted = f"janela de {pin.max_lag_hours} h, max_lag_hours"
    if problem is None:
        # (#145/AC-3) the `max_lag`-only path has no details, so it prints nothing and its summary is what it was
        text = f"### Atraso da versão fixada\n\nA versão {ref.tag} está dentro do atraso aceito ({accepted})."
        append_summary(args.summary, f"{text}\n\n{details}" if details else text)
        if details:
            print(details)
        return 0
    refusal = Refusal(".ontology/version.yml", 0, "lag", "subir a versão e o digest", problem, problem)
    return report("Atraso da versão fixada", [refusal], "", args.summary)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ontology_conformance.py")
    commands = root.add_subparsers(dest="command", required=True)
    image = commands.add_parser("image")
    image.add_argument("--version-file", type=Path, required=True)
    index = commands.add_parser("index")
    index.add_argument("--ontology", type=Path, required=True)
    index.add_argument("--image", required=True)
    index.add_argument("--output", type=Path)
    diff = commands.add_parser("diff")
    source = diff.add_mutually_exclusive_group(required=True)
    source.add_argument("--diff", type=Path)
    source.add_argument("--base")
    source.add_argument("--case", type=Path)
    diff.add_argument("--head")
    diff.add_argument("--surfaces-from-base", action="store_true")
    diff.add_argument("--root", type=Path, default=Path("."))
    diff.add_argument("--dir", default=".ontology")
    diff.add_argument("--generated-index", type=Path)
    diff.add_argument("--summary", type=Path)
    lag = commands.add_parser("lag")
    lag.add_argument("--version-file", type=Path, required=True)
    lag.add_argument("--tags-file", type=Path)
    lag.add_argument("--dates-file", type=Path)
    lag.add_argument("--summary", type=Path)
    return root


HANDLERS: dict[str, Callable[[argparse.Namespace], int]] = {
    "image": command_image,
    "index": command_index,
    "diff": command_diff,
    "lag": command_lag,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "diff" and args.base is not None and args.head is None:
            raise InputError("--base precisa de --head", "")
        return HANDLERS[args.command](args)
    except InputError as error:
        print(error.annotation(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
