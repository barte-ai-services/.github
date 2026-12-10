"""Tests of the REST client of the ontology bump scripts (barte-ai-services/.github#130). No network: the opener is a fake."""

from __future__ import annotations

import json
import sys
import unittest
import urllib.error
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ontology_bump_forge as bf  # noqa: E402  (after the path insert)
from ontology_bump_alert_test import APP_TOKEN, FakeGitHub, FakeResponse  # noqa: E402

# Test doubles carry whatever JSON the forge would return (#130).
Value = Any


class FullPages:
    """An opener that answers every page with a full page of numbers, to prove the read is bounded."""

    def __init__(self) -> None:
        self.requested: list[str] = []
        self.timeouts: list[float] = []

    # reason: a fake of urllib's opener, called with a Request and a timeout (#130)
    def __call__(self, request: Value, *, timeout: float) -> Value:
        self.requested.append(request.full_url)
        self.timeouts.append(timeout)
        return FakeResponse(list(range(bf.PAGE_SIZE)))


class Call(unittest.TestCase):
    def test_the_token_travels_only_in_the_authorization_header(self) -> None:
        fake = FakeGitHub(APP_TOKEN, {"POST /repos/o/r/issues": {"number": 1}})
        answer = bf.Forge(APP_TOKEN, fake).call("POST", "/repos/o/r/issues", {"title": "t"})
        self.assertEqual(answer, {"number": 1})
        self.assertEqual(fake.calls, [("POST", "/repos/o/r/issues", {"title": "t"})])

    def test_a_refusal_names_the_call_and_the_status_and_nothing_else(self) -> None:
        fake = FakeGitHub(APP_TOKEN, {"GET /repos/o/r": 403})
        with self.assertRaises(bf.ForgeError) as raised:
            bf.Forge(APP_TOKEN, fake).call("GET", "/repos/o/r?secret=1")
        self.assertEqual((str(raised.exception), raised.exception.status), ("GET /repos/o/r (403)", 403))

    def test_a_network_failure_has_no_status_and_does_not_show_the_reason(self) -> None:
        def broken(_: Value, *, timeout: float) -> Value:
            raise urllib.error.URLError("dns failed for host-with-detail")

        with self.assertRaises(bf.ForgeError) as raised:
            bf.Forge(APP_TOKEN, broken).call("GET", "/x")
        self.assertEqual((str(raised.exception), raised.exception.status), ("GET /x (URLError)", None))

    def test_an_empty_answer_is_none(self) -> None:
        fake = FakeGitHub(APP_TOKEN, {"DELETE /x": None})
        self.assertEqual(bf.Forge(APP_TOKEN, fake).call("DELETE", "/x"), None)


class Pages(unittest.TestCase):
    def test_a_short_page_ends_the_read(self) -> None:
        fake = FakeGitHub(APP_TOKEN, {"GET /x": [1, 2, 3]})
        self.assertEqual(bf.Forge(APP_TOKEN, fake).pages("/x"), [1, 2, 3])
        self.assertEqual(len(fake.calls), 1)

    def test_the_items_can_sit_under_a_key(self) -> None:
        fake = FakeGitHub(APP_TOKEN, {"GET /x": {"check_runs": [1, 2]}})
        self.assertEqual(bf.Forge(APP_TOKEN, fake).pages("/x", "check_runs"), [1, 2])

    def test_a_list_that_never_ends_is_read_up_to_the_page_limit_and_no_further(self) -> None:
        opener = FullPages()
        items = bf.Forge(APP_TOKEN, opener).pages("/x")
        self.assertEqual(len(opener.requested), bf.MAX_PAGES)
        self.assertEqual(len(items) <= bf.MAX_PAGES * bf.PAGE_SIZE, True)


class Timeout(unittest.TestCase):
    def test_every_call_to_the_forge_has_a_timeout(self) -> None:
        # #130/REL-1: a hung connection must not hold the job until the runner kills it
        opener = FullPages()
        bf.Forge(APP_TOKEN, opener).call("GET", "/x")
        self.assertEqual(opener.timeouts, [bf.TIMEOUT])
        self.assertEqual(0 < bf.TIMEOUT <= 60, True)


class Quote(unittest.TestCase):
    def test_a_label_becomes_one_path_segment(self) -> None:
        self.assertEqual(bf.quote("ontology-bump:red"), "ontology-bump%3Ared")
        self.assertEqual(bf.quote("a/b"), "a%2Fb")
        self.assertEqual(json.loads(json.dumps(bf.quote("x"))), "x")


if __name__ == "__main__":
    unittest.main()
