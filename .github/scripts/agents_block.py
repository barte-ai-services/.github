#!/usr/bin/env python3
"""The managed blocks of AGENTS.md (barte-ai-services/.github#77, plan #78).

Stdlib only. A block is a run of whole lines from `<!-- barte:NAME:start -->` to `<!-- barte:NAME:end -->`, both
included. The source of each block is `agents/NAME-block.md` of barte-ai-services/.github.

    agents_block.py check --block NAME --file FILE --source SOURCE
    agents_block.py sync --blocks-dir DIR --file FILE

`check` compares the block of FILE with the block of SOURCE: exit 0 when equal, 1 when FILE is missing, has no block,
or has a stale one (the diff is printed). `sync` rewrites FILE with every `DIR/*-block.md`: a block already there is
replaced in place, a missing one is appended at the end, a missing FILE is created; text outside the blocks is never
touched, and a second run changes nothing.

Exit codes: 0 ok, 1 the check failed, 2 usage, a bad block name, or a source or file that cannot be used.
"""

from __future__ import annotations

import argparse
import difflib
import errno
import re
import sys
from collections.abc import Sequence
from pathlib import Path

NAME_PATTERN = re.compile(r"[a-z0-9-]+")
SOURCE_SUFFIX = "-block.md"


class BlockError(Exception):
    """An input that cannot be used (exit 2), as opposed to a check that fails (exit 1).

    `reason` is the one field that reaches the log: a sentence this script wrote, never a caught error's text.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def validate_name(name: str) -> str:
    if not NAME_PATTERN.fullmatch(name):
        raise ValueError(f"block name {name!r} does not match ^[a-z0-9-]+$")
    return name


def escape_property(value: str) -> str:
    """Keeps a path from ending the `file=` property of a workflow command or starting another command."""
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A").replace(":", "%3A").replace(",", "%2C")


def escape_message(value: str) -> str:
    """Message data of a workflow command: only `%`, CR and LF need escaping, so a marker stays readable."""
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _markers(name: str) -> tuple[str, str]:
    return f"<!-- barte:{name}:start -->", f"<!-- barte:{name}:end -->"


def _locate(lines: list[str], name: str) -> tuple[int, int] | None:
    """The index of the start line and of the end line, or None when the block is absent."""
    start_marker, end_marker = _markers(validate_name(name))
    start = next((i for i, line in enumerate(lines) if start_marker in line), None)
    if start is None:
        return None
    end = next((i for i in range(start, len(lines)) if end_marker in lines[i]), None)
    if end is None:
        raise BlockError(f"the block {name} starts but never ends (no `{end_marker}`)")
    return start, end


def extract_block(text: str, name: str) -> str | None:
    """The whole lines of the block, markers included, without the final newline; None when absent."""
    lines = text.split("\n")
    found = _locate(lines, name)
    if found is None:
        return None
    return "\n".join(lines[found[0] : found[1] + 1])


def replace_block(text: str, name: str, block: str) -> str:
    """The text with the block in place of the old one, or appended at the end when the text has none."""
    block = block.rstrip("\n")
    lines = text.split("\n")
    found = _locate(lines, name)
    if found is not None:
        return "\n".join(lines[: found[0]] + block.split("\n") + lines[found[1] + 1 :])
    if not text.strip():
        return block + "\n"
    return text.rstrip("\n") + "\n\n" + block + "\n"


def read_text(path: Path, role: str) -> str:
    """The text of a file, or a BlockError whose reason names the path and a reason this script wrote."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise BlockError(f"the {role} {path} is not UTF-8") from error
    except OSError as error:
        code = errno.errorcode.get(error.errno or 0, "unknown")
        raise BlockError(f"the {role} {path} cannot be read (errno {code})") from error


def read_source(path: Path, name: str) -> str:
    text = read_text(path, "source")
    block = extract_block(text, name)
    if block is None:
        raise BlockError(f"the source {path} has no {name} block")
    return block


def check(name: str, file: Path, source: Path) -> int:
    expected = read_source(source, name)
    where = escape_property(str(file))
    if not file.exists():
        print(f"::error file={where}::{file} does not exist. Run the agents-sync workflow, or copy the {name} block "
              f"from agents/{name}-block.md of barte-ai-services/.github into it.")
        return 1
    actual = extract_block(read_text(file, "file"), name)
    if actual is None:
        print(f"::error file={where}::{file} has no {name} block. Run the agents-sync workflow, or copy the block "
              f"from agents/{name}-block.md of barte-ai-services/.github into it.")
        return 1
    if actual != expected:
        print(f"::error file={where}::The {name} block in {file} is stale. Run the agents-sync workflow, or copy the "
              f"block from agents/{name}-block.md of barte-ai-services/.github over it.")
        diff = difflib.unified_diff(
            actual.split("\n"), expected.split("\n"), fromfile=str(file), tofile="source", lineterm=""
        )
        print("\n".join(diff))
        return 1
    print(f"The {name} block in {file} is current.")
    return 0


def sync(blocks_dir: Path, file: Path) -> int:
    sources = sorted(blocks_dir.glob(f"*{SOURCE_SUFFIX}"))
    if not sources:
        raise BlockError(f"{blocks_dir} has no *{SOURCE_SUFFIX} file")
    original = read_text(file, "file") if file.exists() else None
    text = original or ""
    names: list[str] = []
    for source in sources:
        name = source.name[: -len(SOURCE_SUFFIX)]
        try:
            validate_name(name)
        except ValueError as error:
            raise BlockError(f"block name {name!r} does not match ^[a-z0-9-]+$") from error
        before = text
        text = replace_block(text, name, read_source(source, name))
        if text != before:
            names.append(name)
    if text == original:
        print(f"no change: {file} already carries every block")
        return 0
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    print(f"changed: {file} ({', '.join(names)})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="fail when the block of FILE differs from the source")
    check_parser.add_argument("--block", required=True)
    check_parser.add_argument("--file", required=True, type=Path)
    check_parser.add_argument("--source", required=True, type=Path)
    sync_parser = commands.add_parser("sync", help="rewrite FILE with every block of the folder")
    sync_parser.add_argument("--blocks-dir", required=True, type=Path)
    sync_parser.add_argument("--file", required=True, type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "check":
            try:
                validate_name(args.block)
            except ValueError:
                raise BlockError(f"block name {args.block!r} does not match ^[a-z0-9-]+$") from None
            return check(args.block, args.file, args.source)
        return sync(args.blocks_dir, args.file)
    except BlockError as error:
        print(f"::error::{escape_message(error.reason)}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
