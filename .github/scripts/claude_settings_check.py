#!/usr/bin/env python3
"""Checks, and applies, the minimum Claude Code and Codex install of a repository
(barte-ai-services/.github#86, plan #87).

Stdlib only (Python 3.11+ for tomllib). A repository carries four things, one set for each of the two tools:

  1. `.claude/settings.json`  both marketplaces and the minimum plugins (source: agents/claude-settings.json)
  2. `.codex/config.toml`     the same (source: agents/codex-config.toml)
  3. `CLAUDE.md`              exists; the Athena directive in it is the Ahrena installer's to judge
  4. `AGENTS.md`              the same

    claude_settings_check.py [--root .] [--source-dir agents]            check, one `::error` line per problem
    claude_settings_check.py --apply [--root .] [--source-dir agents]    add what is missing, then run the installer
    claude_settings_check.py [--root .] --directive MAIN --directive PREVIOUS    the Athena directive, by the installers

A marketplace of the source must be declared with the same source, repo and ref, and every plugin the source enables
must be enabled. The ref is whatever the source declares: `ahrena` and `barte` are both on main, because the Ahrena is
never pinned (barte-ai-services/.github#181). During the switch from the old pin (plan #184), `ahrena` on
PREVIOUS_AHRENA_REF also passes, with a `::warning` that `--apply` moves it; stage 2 (#185) removes that.
`--directive` runs `install.py --check` of each installer given, in order: the first (ahrena-framework main) decides, and
a later one (the previous pin) is asked only when the first finds the directive stale or absent, and then passes with a
`::warning`. An installer error (exit 2) is not a stale directive and is not retried.
Extra plugins, extra tables and extra keys pass. `--apply` is idempotent: it never flips a disabled plugin, keeps every
other key and its order, and appends the missing Codex tables as text after the existing ones. The one entry it rewrites is
the `ref` of a marketplace of the source that has the same repository (Codex: the same source_type and source): a missing
Claude `ref` is added, a different one is moved to the source's (barte-ai-services/.github#118), so a bump of the pin is one
`--apply` per repository. A marketplace of another repository or source is left as is, and stays a failure. In the Codex
file only the value of that `ref` line changes. It does not write CLAUDE.md or AGENTS.md: the Ahrena installer
(installing-the-agency/scripts/install.py) does, after it.

Exit codes: 0 conforms (or applied), 1 a refusal, 2 a bad source.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# reason: JSON and TOML read from the caller's files, untyped by design (#87)
Doc = dict[str, Any]

CLAUDE_SOURCE = "claude-settings.json"
CODEX_SOURCE = "codex-config.toml"
CODEX_CONFIG = Path(".codex") / "config.toml"
INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md")
CLAUDE_MARKET_FIELDS = ("source", "repo", "ref")
CODEX_MARKET_FIELDS = ("source_type", "source", "ref")
# `#184`: the commit the `ahrena` marketplace and the installer were pinned to (`#118`). It passes only while the org moves to
# main (`#181`), so no repository turns red before its own pull request; stage 2 (`#185`) deletes it.
PREVIOUS_AHRENA_REF = "b68b90f292a491f504ab79354c8d2924ff753ad4"
SWITCHING = {"ahrena": PREVIOUS_AHRENA_REF}


def error(file: str, message: str) -> str:
    return f"::error file={file}::{message}"


def warning(file: str, message: str) -> str:
    return f"::warning file={file}::{message}"


def ref_problem(name: str, market: str, have: object, expected: object) -> str | None:
    """None when the ref is the source's; a warning for the previous pin during the switch; else an error."""
    if have == expected:
        return None
    if expected == "main" and SWITCHING.get(market) == have:
        return warning(name, f"marketplace `{market}`: ref is the previous pin {have!r}, accepted during the switch to 'main' (barte-ai-services/.github#181); run claude_settings_check.py --apply to move it.")
    return error(name, f"marketplace `{market}`: ref is {have!r}, expected {expected!r}.")


def section(document: Doc, key: str) -> Doc:
    value = document.get(key)
    return value if isinstance(value, dict) else {}


def read_json(path: Path) -> Doc:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("the top level is not an object")
    return value


def read_toml(path: Path) -> Doc:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def minimum(source: Doc, plugins: Doc, flag: str) -> list[str]:
    """The plugin ids the source switches on."""
    return [name for name, value in plugins.items() if (value if flag == "" else section({"v": value}, "v").get(flag)) is True]


def claude_problems(name: str, settings: Doc, source: Doc) -> list[str]:
    found: list[str] = []
    markets = section(settings, "extraKnownMarketplaces")
    for market, wanted in section(source, "extraKnownMarketplaces").items():
        have = markets.get(market)
        if not isinstance(have, dict):
            found.append(error(name, f"marketplace `{market}` is missing from extraKnownMarketplaces; run claude_settings_check.py --apply."))
            continue
        have_source = section(have, "source")
        for field in CLAUDE_MARKET_FIELDS:
            expected = section(wanted, "source").get(field)
            if field == "ref":
                problem = ref_problem(name, market, have_source.get(field), expected)
                found += [problem] if problem else []
            elif have_source.get(field) != expected:
                found.append(error(name, f"marketplace `{market}`: source.{field} is {have_source.get(field)!r}, expected {expected!r}."))
    enabled = section(settings, "enabledPlugins")
    for plugin in minimum(source, section(source, "enabledPlugins"), ""):
        if plugin not in enabled:
            found.append(error(name, f"plugin `{plugin}` is missing from enabledPlugins."))
        elif enabled[plugin] is not True:
            found.append(error(name, f"plugin `{plugin}` is disabled in enabledPlugins; the minimum set must be true."))
    return found


def codex_problems(name: str, config: Doc, source: Doc) -> list[str]:
    found: list[str] = []
    markets = section(config, "marketplaces")
    for market, wanted in section(source, "marketplaces").items():
        have = markets.get(market)
        if not isinstance(have, dict):
            found.append(error(name, f"marketplace `{market}` is missing from [marketplaces]; run claude_settings_check.py --apply."))
            continue
        for field in CODEX_MARKET_FIELDS:
            if field == "ref":
                problem = ref_problem(name, market, have.get(field), wanted.get(field))
                found += [problem] if problem else []
            elif have.get(field) != wanted.get(field):
                found.append(error(name, f"marketplace `{market}`: {field} is {have.get(field)!r}, expected {wanted.get(field)!r}."))
    plugins = section(config, "plugins")
    for plugin in minimum(source, section(source, "plugins"), "enabled"):
        table = plugins.get(plugin)
        if not isinstance(table, dict):
            found.append(error(name, f"plugin `{plugin}` is missing from [plugins]."))
        elif table.get("enabled") is not True:
            found.append(error(name, f"plugin `{plugin}` is disabled in [plugins]; the minimum set must be enabled = true."))
    return found


def check(root: Path, settings_rel: str, claude_source: Doc, codex_source: Doc) -> list[str]:
    found: list[str] = []
    settings = root / settings_rel
    if not settings.is_file():
        found.append(error(settings_rel, f"{settings_rel} does not exist. Run claude_settings_check.py --apply (agents/claude-settings.json of barte-ai-services/.github is the source)."))
    else:
        try:
            found += claude_problems(settings_rel, read_json(settings), claude_source)
        except (OSError, ValueError) as exc:
            found.append(error(settings_rel, f"{settings_rel} is not valid JSON: {exc}"))
    config = root / CODEX_CONFIG
    shown = CODEX_CONFIG.as_posix()
    if not config.is_file():
        found.append(error(shown, f"{shown} does not exist. Run claude_settings_check.py --apply (agents/codex-config.toml of barte-ai-services/.github is the source)."))
    else:
        try:
            found += codex_problems(shown, read_toml(config), codex_source)
        except (OSError, ValueError) as exc:
            found.append(error(shown, f"{shown} is not valid TOML: {exc}"))
    for filename in INSTRUCTION_FILES:
        if not (root / filename).is_file():
            found.append(error(filename, f"{filename} does not exist. Run the Ahrena installer (installing-the-agency/scripts/install.py) to write it with the Athena directive."))
    return found


def check_directive(root: Path, installers: Sequence[Path]) -> int:
    """`install.py --check` of each installer in order; the first decides, a later one passes only during the switch (#184)."""
    for index, installer in enumerate(installers):
        if not installer.is_file():
            print(error(str(installer), f"the installer {installer} does not exist."))
            return 2
        done = subprocess.run([sys.executable, "-I", str(installer), "--check", str(root)], capture_output=True, text=True, check=False)
        print(done.stdout + done.stderr, end="")
        if done.returncode == 0:
            if index:
                print(warning("AGENTS.md", f"the Athena directive is the one of the previous Ahrena installer ({installer}), accepted during the switch to main (barte-ai-services/.github#181); run the installer of ahrena-framework main to refresh it."))
            return 0
        if done.returncode != 1:
            print(error("AGENTS.md", f"the installer {installer} failed with exit {done.returncode}; the report is above."))
            return done.returncode
    print(error("AGENTS.md", "the Athena directive is not current for the installer of ahrena-framework main; run it to refresh CLAUDE.md and AGENTS.md."))
    return 1


def align_claude_market(market: str, have: object, wanted: Doc) -> list[str]:
    """Brings the `ref` of a declared marketplace to the source's when its source and repo are the source's; says what was done or left."""
    have_source = section(have, "source") if isinstance(have, dict) else {}
    wanted_source = section(wanted, "source")
    same = all(have_source.get(f) == wanted_source.get(f) for f in ("source", "repo"))
    if same and "ref" in wanted_source and have_source.get("ref") != wanted_source["ref"]:
        note = f"moved marketplace {market} ref {have_source['ref']!r} to {wanted_source['ref']!r}" if "ref" in have_source else f"added ref {wanted_source['ref']} to marketplace {market}"
        have_source["ref"] = wanted_source["ref"]
        return [note]
    if any(have_source.get(f) != wanted_source.get(f) for f in CLAUDE_MARKET_FIELDS):
        return [f"marketplace {market} is declared differently; left as is"]
    return []


def merge_claude(settings: Doc, source: Doc) -> tuple[Doc, list[str]]:
    """The settings with what is missing added, and what was done or left."""
    merged = json.loads(json.dumps(settings))
    notes: list[str] = []
    markets = merged.setdefault("extraKnownMarketplaces", {})
    if not isinstance(markets, dict):
        raise ValueError("extraKnownMarketplaces is not an object")
    for market, wanted in section(source, "extraKnownMarketplaces").items():
        have = markets.get(market)
        if market not in markets:
            markets[market] = json.loads(json.dumps(wanted))
            notes.append(f"added marketplace {market}")
            continue
        notes += align_claude_market(market, have, wanted)
    enabled = merged.setdefault("enabledPlugins", {})
    if not isinstance(enabled, dict):
        raise ValueError("enabledPlugins is not an object")
    for plugin in minimum(source, section(source, "enabledPlugins"), ""):
        if plugin not in enabled:
            enabled[plugin] = True
            notes.append(f"enabled {plugin}")
        elif enabled[plugin] is not True:
            notes.append(f"{plugin} is not enabled; left as is")
    return merged, notes


def toml_table(header: str, values: Doc) -> str:
    lines = [f"[{header}]"] + [f"{key} = {json.dumps(value) if isinstance(value, str) else str(value).lower()}" for key, value in values.items()]
    return "\n".join(lines) + "\n"


def codex_ref_line(text: str, market: str) -> re.Match[str] | None:
    """The `ref = "..."` line of the table `[marketplaces.<market>]` (bare or quoted key), or None when the text does not spell it so."""
    name = re.escape(market)
    header = re.search(rf"^\[[ \t]*marketplaces[ \t]*\.[ \t]*(?:{name}|\"{name}\"|'{name}')[ \t]*\][ \t]*(?:#.*)?$", text, re.MULTILINE)
    if header is None:
        return None
    following = re.search(r"^\[", text[header.end():], re.MULTILINE)
    end = header.end() + following.start() if following else len(text)
    return re.compile(r"^([ \t]*ref[ \t]*=[ \t]*)([\"'])(.*?)\2", re.MULTILINE).search(text, header.end(), end)


def move_codex_ref(text: str, market: str, ref: str) -> str | None:
    """The text with the value of the market's `ref` line replaced, or None unless that is the only change the parser sees."""
    line = codex_ref_line(text, market)
    if line is None:
        return None
    moved = text[: line.start(3)] + ref + text[line.end(3):]
    expected = tomllib.loads(text)
    expected["marketplaces"][market]["ref"] = ref
    try:
        return moved if tomllib.loads(moved) == expected else None
    except tomllib.TOMLDecodeError:
        return None


def align_codex_market(text: str, market: str, wanted: Doc) -> tuple[str, list[str]]:
    """Moves the `ref` of a declared marketplace to the source's when its source_type and source are the source's; says what was done or left."""
    have = section(section(tomllib.loads(text), "marketplaces"), market)
    if all(have.get(f) == wanted.get(f) for f in CODEX_MARKET_FIELDS):
        return text, []
    same = all(have.get(f) == wanted.get(f) for f in ("source_type", "source"))
    if same and "ref" in have and "ref" in wanted:
        moved = move_codex_ref(text, market, wanted["ref"])
        if moved is not None:
            return moved, [f"moved marketplace {market} ref {have['ref']!r} to {wanted['ref']!r}"]
    return text, [f"marketplace {market} is declared differently; left as is"]


def merge_codex(text: str, source: Doc) -> tuple[str, list[str]]:
    """The config text with each differing marketplace ref moved to the source's, and the missing tables appended after the existing ones."""
    config = tomllib.loads(text)
    notes: list[str] = []
    additions: list[str] = []
    markets = section(config, "marketplaces")
    for market, wanted in section(source, "marketplaces").items():
        if market not in markets:
            additions.append(toml_table(f"marketplaces.{market}", wanted))
            notes.append(f"added marketplace {market}")
        else:
            text, found = align_codex_market(text, market, wanted)
            notes += found
    plugins = section(config, "plugins")
    for plugin in minimum(source, section(source, "plugins"), "enabled"):
        if plugin not in plugins:
            additions.append(toml_table(f'plugins."{plugin}"', {"enabled": True}))
            notes.append(f"enabled {plugin}")
        elif section(plugins, plugin).get("enabled") is not True:
            notes.append(f"{plugin} is not enabled; left as is")
    if not additions:
        return text, notes
    lead = "" if not text.strip() else ("\n" if text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n"))
    merged = text + lead + "\n".join(additions)
    tomllib.loads(merged)  # never hand back text the parser rejects
    return merged, notes


def apply(root: Path, settings_rel: str, claude_source: Doc, codex_source_text: str) -> int:
    settings = root / settings_rel
    config = root / CODEX_CONFIG
    shown = CODEX_CONFIG.as_posix()
    changed = False
    try:
        current = read_json(settings) if settings.is_file() else {}
    except (OSError, ValueError) as exc:
        print(error(settings_rel, f"{settings_rel} is not valid JSON, left untouched: {exc}"))
        return 1
    try:
        text = config.read_text(encoding="utf-8") if config.is_file() else ""
        merged_text, codex_notes = merge_codex(text, tomllib.loads(codex_source_text))
    except (OSError, ValueError) as exc:
        print(error(shown, f"{shown} is not valid TOML, left untouched: {exc}"))
        return 1
    try:
        merged, notes = merge_claude(current, claude_source)
    except ValueError as exc:
        print(error(settings_rel, f"{settings_rel}: {exc}, left untouched."))
        return 1
    rendered = json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
    if not settings.is_file() or merged != current:
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(rendered, encoding="utf-8")
        changed = True
    if merged_text != text or not config.is_file():
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(merged_text, encoding="utf-8")
        changed = True
    for note in notes:
        print(f"{settings_rel}: {note}")
    for note in codex_notes:
        print(f"{shown}: {note}")
    print("applied; now run the Ahrena installer for CLAUDE.md and AGENTS.md" if changed else "nothing to change")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=Path("."), help="the repository root")
    parser.add_argument("--source-dir", type=Path, default=Path("agents"), help="the folder with claude-settings.json and codex-config.toml")
    parser.add_argument("--settings", default=".claude/settings.json", help="the Claude settings file, relative to the root")
    parser.add_argument("--apply", action="store_true", help="add what is missing instead of reporting it")
    parser.add_argument("--directive", type=Path, action="append", default=[], help="an install.py whose --check judges the directive; main first, then the previous pin")
    args = parser.parse_args(argv)

    if args.directive:
        return check_directive(args.root, args.directive)

    try:
        claude_source = read_json(args.source_dir / CLAUDE_SOURCE)
        codex_text = (args.source_dir / CODEX_SOURCE).read_text(encoding="utf-8")
        codex_source = tomllib.loads(codex_text)
    except (OSError, ValueError) as exc:
        print(f"::error file={args.source_dir}::the source is unreadable: {exc}", file=sys.stderr)
        return 2

    if args.apply:
        return apply(args.root, args.settings, claude_source, codex_text)
    found = check(args.root, args.settings, claude_source, codex_source)
    for line in found:
        print(line)
    failed = any(line.startswith("::error") for line in found)
    if not failed:
        print("The repository carries the minimum Claude Code and Codex set.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
