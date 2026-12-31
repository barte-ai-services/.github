#!/usr/bin/env python3
"""The 72-hour grace window of handbook-check.yml (barte-ai-services/.github#264, plan #265). Stdlib only.

    handbook_grace.py --history REPO --block FILE --file NAME

REPO is a git repository of barte-ai-services/.github whose HEAD is main, FILE the block a repository carries, and NAME
the instruction file the annotation points at. The block passes, with a `::warning`, when it equals a version of
agents/handbook-block.md that main replaced less than GRACE_HOURS ago. Each version counts from the commit that replaced
it, so a second change does not shorten the window of the first. Exit 0 passes and 1 fails; a history that cannot be
read fails. Versions are compared by git blob id, so a clone without blobs is enough.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple, Sequence

BLOCK_PATH = "agents/handbook-block.md"
SOURCE_REPO = "barte-ai-services/.github"
GRACE_HOURS = 72
HOUR = 3600


class Commit(NamedTuple):
    sha: str
    at: int


class Match(NamedTuple):
    """Where the block sits in the history; `replaced_by` is None for the version main holds now."""

    replaced_by: Commit | None


def annotate(kind: str, file: str, message: str) -> None:
    name = file.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A").replace(":", "%3A").replace(",", "%2C")
    text = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{kind} file={name}::{text}")


def git(repository: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repository), *args], capture_output=True, text=True, check=True).stdout


def block_commits(history: Path) -> list[Commit]:
    """The commits of main that changed the block, newest first; a merge counts as one, from when it reached main."""
    lines = git(history, "log", "--first-parent", "--format=%H %ct", "HEAD", "--", BLOCK_PATH).splitlines()
    if not lines:
        raise ValueError(f"no commit of {history} holds {BLOCK_PATH}")
    return [Commit(sha, int(at)) for sha, at in (line.split() for line in lines)]


def find(history: Path, block: Path) -> Match | None:
    """The newest version equal to `block`, or None when it was never the source."""
    wanted = git(history, "hash-object", "--no-filters", str(block.resolve())).strip()
    replaced_by: Commit | None = None
    for commit in block_commits(history):
        entry = git(history, "ls-tree", commit.sha, "--", BLOCK_PATH).split()
        if entry and entry[2] == wanted:
            return Match(replaced_by)
        replaced_by = commit
    return None


def check(history: Path, block: Path, file: str, now: float) -> int:
    fix = f"Copy {BLOCK_PATH} from {SOURCE_REPO} over it."
    try:
        match = find(history, block)
    except (OSError, ValueError, subprocess.CalledProcessError):
        annotate("error", file, f"The handbook block in {file} is not the current one, and the history of {SOURCE_REPO} could not be read "
                                f"to tell whether it is still inside the {GRACE_HOURS}-hour window. Run the job again. {fix}")
        return 1
    if match is None:
        annotate("error", file, f"The handbook block in {file} is stale. {fix}")
        return 1
    if match.replaced_by is None:
        print(f"The handbook block in {file} is current.")
        return 0
    ends = match.replaced_by.at + GRACE_HOURS * HOUR
    until = datetime.fromtimestamp(ends, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    said = f"The handbook block in {file} is the version that {SOURCE_REPO} commit {match.replaced_by.sha} replaced"
    if now >= ends:
        annotate("error", file, f"{said}, and its {GRACE_HOURS}-hour window is over since {until}. {fix}")
        return 1
    annotate("warning", file, f"{said}. It passes until {until}, {int(ends - now) // HOUR} hours left. {fix}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The grace window of the handbook block.")
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--block", type=Path, required=True)
    parser.add_argument("--file", required=True)
    args = parser.parse_args(argv)
    return check(args.history, args.block, args.file, time.time())


if __name__ == "__main__":
    sys.exit(main())
