#!/usr/bin/env python3
"""The skill packs of the Argos (barte-ai-services/.github#72, plan #81).

A caller of argos.yml names plugins of the barte-forge marketplace in `skill-packs`. The Argos reads each plugin's
`reviewing-*` skills as extra review lenses. This script decides which sources those names mean and which files of
their tarballs become lenses, with the standard library only. It fails closed: any doubt is an error, and the job
stops before the container starts.

    resolve --marketplace FILE --owner OWNER      names come from the env SKILL_PACKS; prints {"sources", "repos"}
    collect --tarball FILE --path PATH --plugin NAME --out DIR   copies the reviewing-* skills of one plugin

The tarball is read member by member, never extracted: only regular files and directories under
`<top>/<path>/skills/reviewing-*/` are written, and a link, a device or a member that escapes is an error.
The record of which plugin brought which skill lives next to the pack folder, never inside it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tarfile
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
REF = re.compile(r"^[A-Za-z0-9._/-]+$")
SKILL_DIR = re.compile(r"^reviewing-[A-Za-z0-9._-]+$")
MAX_FILE_BYTES = 2 * 1024 * 1024
PREFIX = "reviewing-"

Json = dict[str, Any]


class SkillPackError(Exception):
    """A reason the skill packs cannot be built; the CLI prints it as an annotation."""


def parse_names(raw: str) -> list[str]:
    """The names of `raw` separated by comma, space or line, each checked, repeated ones once."""
    names: list[str] = []
    for name in re.split(r"[,\s]+", raw.strip()):
        if not name:
            continue
        if not NAME.match(name):
            raise SkillPackError(f"o nome {name!r} é inválido (invalid): use letras minúsculas, números e hífen")
        if name not in names:
            names.append(name)
    return names


def validate_path(path: object) -> str:
    if not isinstance(path, str) or not path:
        raise SkillPackError("o path da fonte falta ou não é texto")
    if path.startswith("/") or "\\" in path or ".." in path.split("/") or "" in path.split("/") or "." in path.split("/"):
        raise SkillPackError(f"o path {path!r} da fonte não é relativo e limpo")
    return path


def validate_ref(ref: object) -> str:
    if not isinstance(ref, str) or not REF.match(ref) or ".." in ref or ref.startswith(("-", "/")):
        raise SkillPackError(f"o ref {ref!r} da fonte não é um ref aceito")
    return ref


def repo_of(url: object, owner: str) -> str:
    pattern = rf"^https://github\.com/{re.escape(owner)}/([A-Za-z0-9._-]+?)(\.git)?$"
    match = re.match(pattern, url, re.IGNORECASE) if isinstance(url, str) else None
    if not match or match.group(1) in (".", ".."):
        raise SkillPackError(f"a url {url!r} não é de um repositório de {owner} em https://github.com")
    return match.group(1)


def source_of(entry: Mapping[str, Any], owner: str) -> Json:
    name = entry.get("name")
    source = entry.get("source")
    if not isinstance(source, dict) or source.get("source") != "git-subdir":
        raise SkillPackError(f"o plugin {name} não tem fonte git-subdir")
    return {
        "name": name,
        "repo": repo_of(source.get("url"), owner),
        "path": validate_path(source.get("path")),
        "ref": validate_ref(source.get("ref")),
    }


def resolve(names: Sequence[str], market: object, owner: str) -> Json:
    """The sources of `names` in the marketplace, and the distinct repositories they live in."""
    if not isinstance(market, dict) or not isinstance(market.get("plugins"), list):
        raise SkillPackError("o marketplace não tem a lista plugins")
    entries = [p for p in market["plugins"] if isinstance(p, dict)]
    sources: list[Json] = []
    for name in names:
        found = [p for p in entries if p.get("name") == name]
        if not found:
            raise SkillPackError(f"o plugin {name} não está no marketplace da forge")
        if len(found) > 1:
            raise SkillPackError(f"o plugin {name} aparece mais de uma vez no marketplace da forge")
        sources.append(source_of(found[0], owner))
    return {"sources": sources, "repos": sorted({s["repo"] for s in sources})}


def member_parts(member: tarfile.TarInfo) -> tuple[str, ...]:
    name = member.name
    parts = tuple(p for p in name.split("/") if p not in ("", "."))
    if name.startswith("/") or ".." in parts or "\\" in name:
        raise SkillPackError(f"o tarball traz um membro que escapa da pasta: {name!r}")
    return parts


def check_kind(member: tarfile.TarInfo, skill: str) -> None:
    if member.issym():
        raise SkillPackError(f"symlink recusado em {skill}: {member.name!r}")
    if not (member.isfile() or member.isdir()):
        raise SkillPackError(f"membro que não é arquivo nem pasta recusado em {skill}: {member.name!r}")
    if member.isfile() and member.size > MAX_FILE_BYTES:
        raise SkillPackError(f"arquivo grande demais em {skill}: {member.name!r}")


def select(members: Sequence[tarfile.TarInfo], path: str) -> dict[str, list[tuple[tuple[str, ...], tarfile.TarInfo]]]:
    """The members under <top>/<path>/skills/reviewing-*/, by skill, each checked to be a file or a folder."""
    prefix = tuple(path.split("/")) + ("skills",)
    skills: dict[str, list[tuple[tuple[str, ...], tarfile.TarInfo]]] = {}
    top = ""
    for member in members:
        parts = member_parts(member)
        if not parts:
            continue
        top = top or parts[0]
        rest = parts[1:] if parts[0] == top else ()
        if len(rest) < len(prefix) + 1 or rest[: len(prefix)] != prefix:
            continue
        skill = rest[len(prefix)]
        if not skill.startswith(PREFIX):
            continue
        if not SKILL_DIR.match(skill):
            raise SkillPackError(f"o nome de skill {skill!r} tem caracteres que não são aceitos")
        check_kind(member, skill)
        skills.setdefault(skill, []).append((rest[len(prefix) + 1 :], member))
    return skills


def has_skill_md(entries: Sequence[tuple[tuple[str, ...], tarfile.TarInfo]]) -> bool:
    return any(rel == ("SKILL.md",) and member.isfile() for rel, member in entries)


def write_skill(tar: tarfile.TarFile, skill: str, entries: Sequence[tuple[tuple[str, ...], tarfile.TarInfo]], out: Path) -> None:
    root = (out / skill).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for rel, member in entries:
        target = root.joinpath(*rel)
        if root != target.resolve() and root not in target.resolve().parents:
            raise SkillPackError(f"membro fora da skill {skill}: {member.name!r}")
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        source = tar.extractfile(member)
        if source is None:
            raise SkillPackError(f"membro ilegível em {skill}: {member.name!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read())


def refuse_repeated(chosen: Mapping[str, object], origins: Mapping[str, str], out: Path, plugin: str) -> None:
    """Fail when a chosen skill already came from another plugin."""
    for skill in chosen:
        if skill in origins or (out / skill).exists():
            raise SkillPackError(f"a skill {skill} vem de dois plugins: {origins.get(skill, 'outra origem')} e {plugin}")


def collect(tarball: Path, path: str, plugin: str, out: Path, origins: dict[str, str]) -> list[str]:
    """Copy the reviewing-* skills with a SKILL.md of one plugin into `out`; `origins` records skill -> plugin."""
    path = validate_path(path)
    try:
        with tarfile.open(tarball, mode="r:gz") as tar:
            skills = select(tar.getmembers(), path)
            chosen = {s: e for s, e in sorted(skills.items()) if has_skill_md(e)}
            if not chosen:
                raise SkillPackError(f"o plugin {plugin} não traz nenhuma skill reviewing-* com SKILL.md")
            refuse_repeated(chosen, origins, out, plugin)
            for skill, entries in chosen.items():
                write_skill(tar, skill, entries, out)
                origins[skill] = plugin
    except (tarfile.TarError, OSError, EOFError) as error:
        raise SkillPackError(f"o tarball do plugin {plugin} não pôde ser lido ({type(error).__name__})") from error
    return list(chosen)


def load_market(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SkillPackError(f"o marketplace da forge não pôde ser lido ({type(error).__name__})") from error


def run_resolve(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    names = parse_names(env.get("SKILL_PACKS", ""))
    market = load_market(Path(args.marketplace)) if names else {"plugins": []}
    print(json.dumps(resolve(names, market, args.owner), sort_keys=True))
    return 0


def run_collect(args: argparse.Namespace) -> int:
    out = Path(args.out)
    record = out.with_name(out.name + ".origins.json")
    origins: dict[str, str] = json.loads(record.read_text(encoding="utf-8")) if record.exists() else {}
    out.mkdir(parents=True, exist_ok=True)
    copied = collect(Path(args.tarball), args.path, args.plugin, out, origins)
    record.write_text(json.dumps(origins, sort_keys=True), encoding="utf-8")
    print("\n".join(copied))
    return 0


def main(argv: Sequence[str], env: Mapping[str, str]) -> int:
    parser = argparse.ArgumentParser(prog="argos_skill_packs")
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("resolve")
    one.add_argument("--marketplace", required=True)
    one.add_argument("--owner", required=True)
    two = sub.add_parser("collect")
    two.add_argument("--tarball", required=True)
    two.add_argument("--path", required=True)
    two.add_argument("--plugin", required=True)
    two.add_argument("--out", required=True)
    args = parser.parse_args(list(argv))
    try:
        return run_resolve(args, env) if args.command == "resolve" else run_collect(args)
    except SkillPackError as error:
        message = " ".join(str(error).splitlines())
        print(f"::error::argos skill-packs: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    import os

    sys.exit(main(sys.argv[1:], os.environ))
