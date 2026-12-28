#!/usr/bin/env python3
"""A stand-in for the Ahrena installer, for the grace window tests (barte-ai-services/.github#243).

claude_settings_check_test.py copies it into a temporary git repository, one commit per version, with DIRECTIVE and
STALE_EXIT replaced, so the history the grace window reads is built offline. It holds no real directive and no org data.

    install.py ROOT            writes the block into CLAUDE.md and AGENTS.md of ROOT (both when neither exists)
    install.py --check ROOT    reports each present file: an absent block exits 1, a stale one exits STALE_EXIT
                               (0 as ahrena-framework#506 does, 1 once #514 reverts it); a file named `other-failure`
                               at ROOT stands for any other failure of the real check, a missing plugin for example
"""

from __future__ import annotations

import sys
from pathlib import Path

START = "<!-- ahrena:agency:start -->"
END = "<!-- ahrena:agency:end -->"
DIRECTIVE = "Fixture directive, version one."
STALE_EXIT = 1
FILES = ("CLAUDE.md", "AGENTS.md")


def block() -> str:
    return f"{START}\n{DIRECTIVE}\n{END}"


def region(text: str) -> str | None:
    start = text.find(START)
    end = text.find(END, start)
    return text[start : end + len(END)] if start >= 0 and end >= 0 else None


def targets(root: Path) -> list[Path]:
    present = [root / name for name in FILES if (root / name).is_file()]
    return present or [root / name for name in FILES]


def write(root: Path) -> int:
    for path in targets(root):
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        found = region(text)
        path.write_text(text.replace(found, block()) if found else text + "\n" + block() + "\n", encoding="utf-8")
        print(f"wrote the directive in {path.name}")
    return 0


def check(root: Path) -> int:
    code = 0
    for path in targets(root):
        found = region(path.read_text(encoding="utf-8")) if path.is_file() else None
        if found is None:
            print(f"directive ABSENT from {path.name}")
            code = 1
        elif found != block():
            print(f"directive STALE in {path.name}")
            code = max(code, STALE_EXIT)
        else:
            print(f"directive present and current in {path.name}")
    if (root / "other-failure").exists():
        print("plugin: a plugin of the agency is missing")
        code = 1
    return code


def main(argv: list[str]) -> int:
    args = argv[1:]
    if args[:1] == ["--check"]:
        return check(Path(args[1]))
    return write(Path(args[0]))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
