"""Which callers of the ontology bump have `allow_auto_merge` off (barte-ai-services/.github#130).

The herald (argos-auto-merge.yml) enables auto-merge only in a repository that allows it, so the bump pull request of a caller that
does not stays open, green and approved, until a person clicks. This only reports. It changes no setting and writes nothing:
the template (barte-ai-platform) has the setting off on purpose, by .github/platform-repos.json of the infra, and turning it
on is a decision of its own.

    GH_TOKEN=... python3 ontology_auto_merge_report.py --org barte-ai-services
    GH_TOKEN=... python3 ontology_auto_merge_report.py --repo barte-ai-services/brain --repo barte-ai-services/loom

The callers are found by the code search for the `uses:` line of the reusable workflow, unless `--repo` names them. One line
per caller that is not `on`: `off`, or `unknown` (the repository could not be read), a tab, the repository; then a summary line.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping, Sequence

import ontology_bump_forge as bf

REUSABLE = "barte-ai-services/.github/.github/workflows/ontology-pin-bump.yml"
REPOSITORY = "[A-Za-z0-9._-]+/[A-Za-z0-9._-]+"


class ReportError(Exception):
    """An input the report refuses: exit 2."""


def callers_in(forge: bf.Forge, org: str) -> list[str]:
    query = bf.quote(f'"{REUSABLE}" org:{org} path:.github/workflows')
    names = {item["repository"]["full_name"] for item in forge.pages(f"/search/code?q={query}", "items")}
    return sorted(names)


def allows_auto_merge(forge: bf.Forge, repository: str) -> str:
    try:
        return "on" if forge.call("GET", f"/repos/{repository}")["allow_auto_merge"] else "off"
    except bf.ForgeError:
        return "unknown"


def check_names(names: Sequence[str]) -> list[str]:
    for name in names:
        if not re.fullmatch(REPOSITORY, name) or ".." in name.split("/") or "." in name.split("/"):
            raise ReportError(f"{name!r} is not owner/name")
    return sorted(names)


def main(argv: Sequence[str] | None = None, opener: bf.Opener | None = None, env: Mapping[str, str] | None = None) -> int:
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    top.add_argument("--org", default="barte-ai-services")
    top.add_argument("--repo", action="append", default=[])
    args = top.parse_args(argv)
    environ = os.environ if env is None else env
    try:
        if not environ.get("GH_TOKEN"):
            raise ReportError("GH_TOKEN is not in the environment")
        forge = bf.Forge(environ["GH_TOKEN"], opener)
        repositories = check_names(args.repo) if args.repo else callers_in(forge, args.org)
        states = {name: allows_auto_merge(forge, name) for name in repositories}
    except (ReportError, bf.ForgeError) as error:
        print(f"::error::{error}", file=sys.stderr)
        return 2
    for name, state in sorted(states.items(), key=lambda item: (item[1] != "off", item[0])):
        if state != "on":
            print(f"{state}\t{name}")
    off = sum(1 for state in states.values() if state == "off")
    print(f"{off} of {len(states)} callers do not allow auto-merge: the herald does not merge their bump pull request")
    return 0


if __name__ == "__main__":
    sys.exit(main())
