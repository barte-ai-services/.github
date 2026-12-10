"""The report of the callers of the ontology bump that do not allow auto-merge (barte-ai-services/.github#130).

Offline: the forge is a fake injected into the script. The report reads and changes nothing.

    python3 -m unittest discover -s .github/scripts -p ontology_auto_merge_report_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from typing import Any

# Test doubles carry whatever JSON the forge would return, so the shape is only known where a test reads it. (#130)
Value = Any
Json = dict[str, Value]

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ontology_auto_merge_report as report  # noqa: E402  (after the path insert)
from ontology_bump_alert_test import FakeGitHub  # noqa: E402

TOKEN = "report-token-secret"
SEARCH = "/search/code"


def routes(settings: dict[str, bool | int]) -> Json:
    found = {"total_count": len(settings), "items": [{"repository": {"full_name": f"barte-ai-services/{name}"}} for name in settings]}
    repos = {f"GET /repos/barte-ai-services/{name}": ({"full_name": f"barte-ai-services/{name}", "allow_auto_merge": value} if not isinstance(value, int) or isinstance(value, bool) else value) for name, value in settings.items()}
    return {f"GET {SEARCH}": found, **repos}


def invoke(argv: list[str], fake: FakeGitHub, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = report.main(argv, opener=fake, env=env or {"GH_TOKEN": TOKEN})
    return code, out.getvalue(), err.getvalue()


class Report(unittest.TestCase):
    def test_it_lists_the_callers_that_do_not_allow_auto_merge(self) -> None:
        # #130/AC-1: today brain and barte-ai-platform
        fake = FakeGitHub(TOKEN, routes({"brain": False, "barte-ai-platform": False, "loom": True, "guild": True}))
        code, out, _ = invoke(["--org", "barte-ai-services"], fake)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[:2], ["off\tbarte-ai-services/barte-ai-platform", "off\tbarte-ai-services/brain"])
        self.assertIn("2 of 4", out)
        self.assertNotIn("loom", out.split("2 of 4")[0])

    def test_a_repository_it_cannot_read_is_reported_as_unknown_not_as_on(self) -> None:
        fake = FakeGitHub(TOKEN, routes({"brain": 404, "loom": True}))
        code, out, _ = invoke(["--org", "barte-ai-services"], fake)
        self.assertEqual(code, 0)
        self.assertIn("unknown\tbarte-ai-services/brain", out)

    def test_explicit_repositories_skip_the_search(self) -> None:
        fake = FakeGitHub(TOKEN, routes({"brain": False}))
        code, out, _ = invoke(["--repo", "barte-ai-services/brain"], fake)
        self.assertEqual(code, 0)
        self.assertIn("off\tbarte-ai-services/brain", out)
        self.assertNotIn(SEARCH, fake.paths())

    def test_it_only_reads(self) -> None:
        # it reports; it changes nothing (#130)
        fake = FakeGitHub(TOKEN, routes({"brain": False}))
        invoke(["--org", "barte-ai-services"], fake)
        self.assertEqual(fake.writes(), [])

    def test_it_never_prints_the_token_and_a_search_failure_exits_2(self) -> None:
        fake = FakeGitHub(TOKEN, {f"GET {SEARCH}": 403})
        code, out, err = invoke(["--org", "barte-ai-services"], fake)
        self.assertEqual(code, 2)
        self.assertNotIn(TOKEN, out + err)

    def test_a_repository_name_that_is_not_owner_slash_name_is_refused(self) -> None:
        code, _, err = invoke(["--repo", "../x"], FakeGitHub(TOKEN, {}))
        self.assertEqual(code, 2)
        self.assertIn("owner/name", err)

    def test_a_missing_token_exits_2(self) -> None:
        self.assertEqual(invoke(["--org", "x"], FakeGitHub(TOKEN, {}), env={})[0], 2)


class Contract(unittest.TestCase):
    def test_scripts_test_runs_this_file(self) -> None:
        text = (HERE.parent / "workflows" / "scripts-test.yml").read_text(encoding="utf-8")
        self.assertIn("ontology_auto_merge_report_test.py", text)


if __name__ == "__main__":
    unittest.main()
