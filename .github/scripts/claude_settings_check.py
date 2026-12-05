#!/usr/bin/env python3
"""Checks that a repository's .claude/settings.json carries the minimum Claude Code set
(barte-ai-services/.github#86, plan #87).

Stdlib only: claude-settings-check.yml runs this script against agents/claude-settings.json, the one source.

    claude_settings_check.py --settings .claude/settings.json --source agents/claude-settings.json

The settings must declare every marketplace of the source with the same source, repo and ref, and enable every plugin
the source enables. Extra plugins and extra keys (permissions, $schema) pass. One `::error` line per problem.

Exit codes: 0 conforms, 1 a refusal, 2 a bad source.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# reason: JSON read from the caller's files, untyped by design (#87)
Json = dict[str, Any]

MARKETPLACE_FIELDS = ("source", "repo", "ref")


def error(settings: str, message: str) -> str:
    return f"::error file={settings}::{message}"


def read_object(path: Path) -> Json:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("the top level is not an object")
    return value


def section(document: Json, key: str) -> Json:
    value = document.get(key)
    return value if isinstance(value, dict) else {}


def problems(settings_name: str, settings: Json, source: Json) -> list[str]:
    found: list[str] = []
    markets = section(settings, "extraKnownMarketplaces")
    for name, wanted in section(source, "extraKnownMarketplaces").items():
        have = markets.get(name)
        if not isinstance(have, dict):
            found.append(error(settings_name, f"marketplace `{name}` is missing from extraKnownMarketplaces; copy it from agents/claude-settings.json."))
            continue
        have_source = section(have, "source")
        for field in MARKETPLACE_FIELDS:
            expected = section(wanted, "source").get(field)
            if have_source.get(field) != expected:
                found.append(error(settings_name, f"marketplace `{name}`: source.{field} is {have_source.get(field)!r}, expected {expected!r}."))
    enabled = section(settings, "enabledPlugins")
    for plugin, on in section(source, "enabledPlugins").items():
        if not on:
            continue
        if plugin not in enabled:
            found.append(error(settings_name, f"plugin `{plugin}` is missing from enabledPlugins."))
        elif enabled[plugin] is not True:
            found.append(error(settings_name, f"plugin `{plugin}` is disabled in enabledPlugins; the minimum set must be true."))
    return found


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--settings", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args(argv)

    try:
        source = read_object(args.source)
    except (OSError, ValueError) as exc:
        print(f"::error file={args.source}::the source is unreadable: {exc}", file=sys.stderr)
        return 2

    name = str(args.settings)
    if not args.settings.is_file():
        print(error(name, f"{name} does not exist. Copy agents/claude-settings.json from barte-ai-services/.github into it."))
        return 1
    try:
        settings = read_object(args.settings)
    except (OSError, ValueError) as exc:
        print(error(name, f"{name} is not valid JSON: {exc}"))
        return 1

    found = problems(name, settings, source)
    for line in found:
        print(line)
    if not found:
        print(f"{name} carries the minimum Claude Code set.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
