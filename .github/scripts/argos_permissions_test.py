"""The jobs of the Argos reusable hold only the permissions they use (#112).

The `review` job hands its token to the Argos and the Erodos container as GH_TOKEN, so it must not
carry `checks: write`: with it the model could create a green `argos/verdict` check run and defeat
the guardrail of #108. Reads .github/workflows/argos.yml as text, standard library only.

    python3 -m unittest discover -s .github/scripts -p argos_permissions_test.py -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "argos.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")


def jobs() -> dict[str, list[str]]:
    """Each job under `jobs:`, by name, as its lines."""
    lines = TEXT.splitlines()
    start = lines.index("jobs:") + 1
    found: dict[str, list[str]] = {}
    name = ""
    for line in lines[start:]:
        match = re.fullmatch(r"  ([A-Za-z0-9_-]+):", line)
        if match:
            name = match.group(1)
            found[name] = []
        elif name:
            found[name].append(line)
    return found


def permissions(job: list[str]) -> dict[str, str] | None:
    """The job's own `permissions:` block as a scope-to-level map, or None when it declares none."""
    for index, line in enumerate(job):
        if line == "    permissions:":
            scopes: dict[str, str] = {}
            for entry in job[index + 1:]:
                match = re.fullmatch(r"      ([a-z-]+): (read|write|none)(?: +#.*)?", entry)
                if match:
                    scopes[match.group(1)] = match.group(2)
                elif entry.strip() and not entry.strip().startswith("#"):
                    break
            return scopes
    return None


class ArgosPermissions(unittest.TestCase):
    def test_review_declares_permissions_without_checks_write(self) -> None:
        """#112/AC-1: `review` declares its own permissions and none of them is `checks: write`."""
        scopes = permissions(jobs()["review"])
        self.assertIsNotNone(scopes, "the review job declares no permissions: block")
        self.assertNotEqual(scopes.get("checks"), "write")
        self.assertEqual(scopes.get("contents"), "read")

    def test_only_verdict_has_checks_write(self) -> None:
        """#112/AC-2: of all jobs, only `verdict` has `checks: write`."""
        writers = sorted(name for name, job in jobs().items() if (permissions(job) or {}).get("checks") == "write")
        self.assertEqual(writers, ["verdict"])

    def test_every_job_declares_permissions(self) -> None:
        """#112/AC-3: no job inherits its caller's permissions."""
        missing = sorted(name for name, job in jobs().items() if permissions(job) is None)
        self.assertEqual(missing, [])

    def test_review_asks_no_more_than_the_caller_documents(self) -> None:
        """#112/AC-3: the review job asks only for what the header and the template give callers."""
        allowed = {
            "contents": {"read"}, "pull-requests": {"write"}, "issues": {"write"},
            "actions": {"read"}, "checks": {"read"}, "statuses": {"read"},
        }
        for scope, level in (permissions(jobs()["review"]) or {}).items():
            self.assertIn(level, allowed.get(scope, set()), f"{scope}: {level}")


if __name__ == "__main__":
    unittest.main()
