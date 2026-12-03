"""The dependency audit (barte-ai-services/.github#67): the evaluator, the script's pins and the reusable workflow.

Offline: the evaluator reads an osv-scanner JSON fixture, so no network and no osv-scanner binary are needed. The
run that downloads the tool and queries api.osv.dev is test-dependency-audit.sh.

    python3 -m unittest .github/scripts/dependency_audit_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import dependency_audit  # noqa: E402  (after the path insert)

# #67: osv-scanner JSON, untyped by design
Json = dict[str, Any]


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


WORKFLOW = read_text(REPO / ".github" / "workflows" / "dependency-audit.yml")
SCRIPT = read_text(HERE / "dependency-audit.sh")
DOC = read_text(REPO / "docs" / "dependency-audit.md")

TODAY = "2026-12-03"


def package(vulns: list[Json], groups: list[Json]) -> Json:
    """A lodash 4.17.15 package from npm, the one every fixture here is about."""
    return {
        "package": {"name": "lodash", "version": "4.17.15", "ecosystem": "npm"},
        "groups": groups,
        "vulnerabilities": vulns,
    }


def vuln(vid: str, aliases: list[str] | None = None, db_severity: str | None = None, fixed: str | None = None) -> Json:
    out: Json = {"id": vid, "aliases": aliases or [], "database_specific": {}}
    if db_severity:
        out["database_specific"]["severity"] = db_severity
    if fixed:
        out["affected"] = [
            {
                "package": {"name": "lodash", "ecosystem": "npm"},
                "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": fixed}]}],
            }
        ]
    return out


def group(ids: list[str], aliases: list[str], score: str = "") -> Json:
    return {"ids": ids, "aliases": aliases, "max_severity": score}


def results(*packages: Json, source: str = "/work/repo/package-lock.json") -> Json:
    return {"results": [{"source": {"path": source, "type": "lockfile"}, "packages": list(packages)}]}


HIGH = results(
    package(
        [vuln("GHSA-p6mc-m468-83gw", ["CVE-2020-8203"], "HIGH", fixed="4.17.19")],
        [group(["GHSA-p6mc-m468-83gw"], ["CVE-2020-8203", "GHSA-p6mc-m468-83gw"], "7.4")],
    )
)


def audit(osv: Json, exceptions: str | None = None, today: str = TODAY) -> tuple[int, str]:
    """Runs the evaluator's main on a fixture and returns (exit code, what it printed)."""
    with tempfile.TemporaryDirectory() as tmp:
        res = Path(tmp) / "osv.json"
        res.write_text(json.dumps(osv), encoding="utf-8")
        argv = ["--results", str(res), "--root", "/work/repo", "--today", today]
        if exceptions is not None:
            exc = Path(tmp) / "exceptions.txt"
            exc.write_text(exceptions, encoding="utf-8")
            argv += ["--exceptions", str(exc)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = dependency_audit.main(argv)
    return code, out.getvalue()


class BlockingFindings(unittest.TestCase):
    def test_high_vulnerability_fails_and_names_id_package_and_version(self) -> None:
        code, out = audit(HIGH)
        self.assertEqual(code, 1)
        self.assertIn("GHSA-p6mc-m468-83gw", out)
        self.assertIn("CVE-2020-8203", out)
        self.assertIn("lodash", out)
        self.assertIn("4.17.15", out)
        self.assertIn("package-lock.json", out)
        self.assertIn("4.17.19", out)  # #67: the fixed version, when OSV gives one

    def test_critical_by_database_severity_without_score_fails(self) -> None:
        osv = results(package([vuln("GHSA-aaaa-bbbb-cccc", [], "CRITICAL")], [group(["GHSA-aaaa-bbbb-cccc"], [])]))
        code, out = audit(osv)
        self.assertEqual(code, 1)
        self.assertIn("GHSA-aaaa-bbbb-cccc", out)

    def test_score_exactly_seven_is_high(self) -> None:
        osv = results(package([vuln("GHSA-7777", [])], [group(["GHSA-7777"], [], "7.0")]))
        self.assertEqual(audit(osv)[0], 1)

    def test_database_high_blocks_even_when_the_score_is_lower(self) -> None:
        osv = results(package([vuln("GHSA-6969", [], "HIGH")], [group(["GHSA-6969"], [], "6.9")]))
        self.assertEqual(audit(osv)[0], 1)

    def test_no_published_severity_fails_closed(self) -> None:
        osv = results(package([vuln("GO-2026-0001")], [group(["GO-2026-0001"], [])]))
        code, out = audit(osv)
        self.assertEqual(code, 1)
        self.assertIn("GO-2026-0001", out)
        self.assertIn("sem severidade publicada", out)

    def test_moderate_and_low_are_reported_and_do_not_fail(self) -> None:
        osv = results(
            package(
                [vuln("GHSA-mmmm", [], "MODERATE"), vuln("GHSA-llll", [], "LOW")],
                [group(["GHSA-mmmm"], [], "5.3"), group(["GHSA-llll"], [], "")],
            )
        )
        code, out = audit(osv)
        self.assertEqual(code, 0)
        self.assertIn("GHSA-mmmm", out)
        self.assertIn("GHSA-llll", out)

    def test_no_findings_passes(self) -> None:
        self.assertEqual(audit({"results": []})[0], 0)


class FailClosed(unittest.TestCase):
    """REL-4: a report the evaluator cannot read as complete is never a pass."""

    def test_json_without_a_results_list_is_a_tool_error_naming_fields_only(self) -> None:
        for body in ({}, {"results": None}, {"results": {"a": 1}}, {"results": "SECRET-FRAGMENT"}):
            with self.subTest(body=body), tempfile.TemporaryDirectory() as tmp:
                res = Path(tmp) / "osv.json"
                res.write_text(json.dumps(body), encoding="utf-8")
                err = io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    code = dependency_audit.main(["--results", str(res)])
                self.assertEqual(code, 2)
                self.assertIn("results", err.getvalue())
                self.assertNotIn("SECRET-FRAGMENT", err.getvalue())

    def test_a_vulnerability_in_no_group_is_its_own_blocking_finding(self) -> None:
        osv = results(package([vuln("GHSA-orphan-high", ["CVE-2024-1"], "HIGH")], []))
        code, out = audit(osv)
        self.assertEqual(code, 1)
        self.assertIn("GHSA-orphan-high", out)
        self.assertIn("CVE-2024-1", out)
        self.assertIn("lodash 4.17.15", out)

    def test_a_vulnerability_in_no_group_without_severity_blocks_as_unpublished(self) -> None:
        code, out = audit(results(package([vuln("GO-2024-0001")], [])))
        self.assertEqual(code, 1)
        self.assertIn("sem severidade publicada", out)

    def test_a_vulnerability_in_no_group_that_is_moderate_does_not_fail(self) -> None:
        code, out = audit(results(package([vuln("GHSA-orphan-mod", [], "MODERATE")], [])))
        self.assertEqual(code, 0)
        self.assertIn("GHSA-orphan-mod", out)

    def test_a_vulnerability_already_in_a_group_is_not_counted_twice(self) -> None:
        code, out = audit(HIGH)
        self.assertEqual(code, 1)
        self.assertIn("1 achado(s) no total", out)

    def test_an_orphan_vulnerability_can_be_excepted_by_its_id(self) -> None:
        osv = results(package([vuln("GHSA-orphan-high", [], "HIGH")], []))
        code, _ = audit(osv, "GHSA-orphan-high | motivo | 2026-12-31\n")
        self.assertEqual(code, 0)

    def test_scanner_exit_1_with_no_findings_is_a_tool_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "osv.json"
            res.write_text(json.dumps({"results": []}), encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = dependency_audit.main(["--results", str(res), "--scanner-exit", "1"])
        self.assertEqual(code, 2)
        self.assertIn("scanner", err.getvalue())

    def test_scanner_exit_1_with_findings_is_judged_on_the_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "osv.json"
            res.write_text(json.dumps(HIGH), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                code = dependency_audit.main(["--results", str(res), "--scanner-exit", "1"])
        self.assertEqual(code, 1)

    def test_scanner_exit_0_with_no_findings_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "osv.json"
            res.write_text(json.dumps({"results": []}), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                code = dependency_audit.main(["--results", str(res), "--scanner-exit", "0"])
        self.assertEqual(code, 0)

    def test_the_script_hands_the_scanner_exit_to_the_evaluator(self) -> None:
        self.assertIn('--scanner-exit "$code"', SCRIPT)


class Exceptions(unittest.TestCase):
    def test_valid_exception_by_id_passes_and_reports_the_excepted_vulnerability(self) -> None:
        code, out = audit(HIGH, "GHSA-p6mc-m468-83gw | no exploit path, only dev tooling | 2026-12-31\n")
        self.assertEqual(code, 0)
        self.assertIn("GHSA-p6mc-m468-83gw", out)
        self.assertIn("excecao", out)

    def test_valid_exception_by_alias_passes(self) -> None:
        code, _ = audit(HIGH, "CVE-2020-8203 | motivo | 2026-12-31\n")
        self.assertEqual(code, 0)

    def test_exception_dated_today_is_still_valid(self) -> None:
        code, _ = audit(HIGH, f"CVE-2020-8203 | motivo | {TODAY}\n")
        self.assertEqual(code, 0)

    def test_expired_exception_fails_and_names_it(self) -> None:
        code, out = audit(HIGH, "CVE-2020-8203 | motivo | 2026-12-02\n")
        self.assertEqual(code, 1)
        self.assertIn("vencida", out)
        self.assertIn("CVE-2020-8203", out)
        self.assertIn("2026-12-02", out)

    def test_expired_exception_that_matches_nothing_still_fails(self) -> None:
        code, out = audit({"results": []}, "CVE-1999-0001 | motivo | 2020-01-01\n")
        self.assertEqual(code, 1)
        self.assertIn("CVE-1999-0001", out)

    def test_malformed_line_fails_naming_the_line(self) -> None:
        code, out = audit(HIGH, "# header\n\nCVE-2020-8203 sem separador\n")
        self.assertEqual(code, 1)
        self.assertIn("linha 3", out)

    def test_exception_without_reason_or_with_bad_date_is_malformed(self) -> None:
        for line in ("CVE-2020-8203 |  | 2026-12-31", "CVE-2020-8203 | motivo | 31/12/2026", "CVE-2020-8203 | motivo | 2026-13-40"):
            with self.subTest(line=line):
                code, out = audit(HIGH, line + "\n")
                self.assertEqual(code, 1)
                self.assertIn("linha 1", out)

    def test_comments_and_blank_lines_are_ignored(self) -> None:
        code, _ = audit(HIGH, "# a comment\n\n   \nCVE-2020-8203 | motivo | 2026-12-31\n")
        self.assertEqual(code, 0)

    def test_unused_exception_is_a_notice_and_does_not_fail(self) -> None:
        code, out = audit(HIGH, "CVE-2020-8203 | motivo | 2026-12-31\nCVE-1999-0001 | outra | 2026-12-31\n")
        self.assertEqual(code, 0)
        self.assertIn("sem uso", out)
        self.assertIn("CVE-1999-0001", out)

    def test_exception_for_one_vulnerability_does_not_cover_another(self) -> None:
        osv = results(
            package(
                [vuln("GHSA-one", ["CVE-1"], "HIGH"), vuln("GHSA-two", ["CVE-2"], "HIGH")],
                [group(["GHSA-one"], ["CVE-1"], "8.0"), group(["GHSA-two"], ["CVE-2"], "8.0")],
            )
        )
        code, out = audit(osv, "CVE-1 | motivo | 2026-12-31\n")
        self.assertEqual(code, 1)
        self.assertIn("GHSA-two", out)

    def test_missing_exceptions_file_given_explicitly_is_a_usage_error(self) -> None:
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            res = Path(tmp) / "osv.json"
            res.write_text("{}", encoding="utf-8")
            code = dependency_audit.main(["--results", str(res), "--exceptions", str(Path(tmp) / "nope.txt")])
        self.assertEqual(code, 2)

    def test_unreadable_results_are_a_tool_error_not_a_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()):
            res = Path(tmp) / "osv.json"
            res.write_text("not json", encoding="utf-8")
            code = dependency_audit.main(["--results", str(res)])
        self.assertEqual(code, 2)

    def test_tool_error_log_names_the_error_type_and_the_input_never_its_text(self) -> None:
        secret = "/srv/private-dir/osv-secret-fragment.json"
        for argv, expected_input in (
            (["--results", secret], "scanner"),
            (["--results", "{RES}", "--exceptions", secret], "exceptions"),
        ):
            with self.subTest(failing=expected_input), tempfile.TemporaryDirectory() as tmp:
                res = Path(tmp) / "osv.json"
                res.write_text("{}", encoding="utf-8")
                err = io.StringIO()
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    code = dependency_audit.main([str(res) if a == "{RES}" else a for a in argv])
                logged = err.getvalue()
                self.assertEqual(code, 2)
                self.assertNotIn("osv-secret-fragment", logged)
                self.assertNotIn("private-dir", logged)
                self.assertIn("FileNotFoundError", logged)
                self.assertIn(expected_input, logged)

    def test_invalid_json_log_does_not_echo_the_fragment(self) -> None:
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(err):
            res = Path(tmp) / "osv.json"
            res.write_text("{ghp-fragment-in-json", encoding="utf-8")
            code = dependency_audit.main(["--results", str(res)])
        self.assertEqual(code, 2)
        self.assertNotIn("ghp-fragment", err.getvalue())
        self.assertIn("JSONDecodeError", err.getvalue())
        self.assertIn("scanner", err.getvalue())


class ReviewDateCeiling(unittest.TestCase):
    """#67: a review date is at most 90 days from today (UTC); 2026-12-03 + 90 days is 2027-03-03."""

    def test_an_exception_reviewed_exactly_90_days_ahead_is_valid(self) -> None:
        code, _ = audit(HIGH, "CVE-2020-8203 | motivo | 2027-03-03\n")
        self.assertEqual(code, 0)

    def test_an_exception_reviewed_91_days_ahead_fails_naming_the_id_and_the_maximum_date(self) -> None:
        code, out = audit(HIGH, "CVE-2020-8203 | motivo | 2027-03-04\n")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"CVE-2020-8203.*2027-03-04")
        self.assertIn("2027-03-03", out)
        self.assertIn("90 dias", out)

    def test_an_exception_beyond_the_ceiling_does_not_excuse_its_finding(self) -> None:
        _, out = audit(HIGH, "CVE-2020-8203 | motivo | 2099-01-01\n")
        self.assertRegex(out, r"BLOQUEIA: HIGH.*GHSA-p6mc-m468-83gw")
        self.assertNotIn("excecao ate", out)

    def test_an_exception_beyond_the_ceiling_that_matches_nothing_still_fails(self) -> None:
        code, out = audit(results(), "CVE-9999-0001 | motivo | 2099-01-01\n")
        self.assertEqual(code, 1)
        self.assertIn("CVE-9999-0001", out)

    def test_the_ceiling_moves_with_today(self) -> None:
        code, _ = audit(HIGH, "CVE-2020-8203 | motivo | 2027-03-04\n", today="2026-12-04")
        self.assertEqual(code, 0)

    def test_the_doc_and_the_help_document_the_ceiling(self) -> None:
        self.assertTrue("90 dias" in DOC and "alem do limite" in DOC, "doc sem o teto de 90 dias")
        self.assertIn("90 days", SCRIPT)

    def test_the_summary_line_counts_the_exceptions_beyond_the_ceiling(self) -> None:
        _, out = audit(HIGH, "CVE-2020-8203 | motivo | 2099-01-01\n")
        self.assertIn("1 excecao(oes) alem do limite", out)


def inventory(*names: str) -> Json:
    """An osv-scanner inventory (`--all-packages`, no query): one package per name, across two lockfiles."""
    pkgs = [{"package": {"name": n, "version": "1.0.0", "ecosystem": "npm"}} for n in names]
    return {"results": [{"source": {"path": "/r/package-lock.json"}, "packages": pkgs[:2]},
                        {"source": {"path": "/r/sub/package-lock.json"}, "packages": pkgs[2:]}]}


class PrivatePrefixes(unittest.TestCase):
    """#67: a private prefix or scope (`@barte/*`) is expanded to the exact names the lockfiles hold, before the query."""

    NAMES = ("@barte/a", "lodash", "@barte/b", "@barteish/c", "github.com/barte-ai-services/x")

    def test_a_scope_expands_to_every_name_under_it_across_lockfiles(self) -> None:
        self.assertEqual(dependency_audit.private_names(inventory(*self.NAMES), ["@barte/*"]), ["@barte/a", "@barte/b"])

    def test_a_scope_does_not_match_a_longer_sibling_scope(self) -> None:
        self.assertNotIn("@barteish/c", dependency_audit.private_names(inventory(*self.NAMES), ["@barte/*"]))

    def test_a_go_module_prefix_expands(self) -> None:
        got = dependency_audit.private_names(inventory(*self.NAMES), ["github.com/barte-ai-services/*"])
        self.assertEqual(got, ["github.com/barte-ai-services/x"])

    def test_several_prefixes_are_joined_without_repeats(self) -> None:
        got = dependency_audit.private_names(inventory(*self.NAMES), ["@barte/*", "@barte/*", "@barteish/*"])
        self.assertEqual(got, ["@barte/a", "@barte/b", "@barteish/c"])

    def test_a_prefix_that_matches_nothing_gives_no_name(self) -> None:
        self.assertEqual(dependency_audit.private_names(inventory(*self.NAMES), ["@nada/*"]), [])

    def test_the_command_prints_one_name_per_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inv = Path(tmp) / "inventory.json"
            inv.write_text(json.dumps(inventory(*self.NAMES)), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = dependency_audit.main(["--results", str(inv), "--expand-private", "@barte/*"])
        self.assertEqual((code, out.getvalue()), (0, "@barte/a\n@barte/b\n"))

    def test_an_inventory_without_a_results_list_is_a_tool_error_that_prints_no_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inv = Path(tmp) / "inventory.json"
            inv.write_text("{}", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = dependency_audit.main(["--results", str(inv), "--expand-private", "@barte/*"])
        self.assertEqual((code, out.getvalue()), (2, ""))

    def test_the_script_expands_offline_before_the_query_and_fails_closed(self) -> None:
        self.assertRegex(SCRIPT, r'--offline[^\n]*\n?[^\n]*--all-packages|--all-packages[^\n]*--offline')
        self.assertIn("--expand-private", SCRIPT)
        self.assertIn("nao consegui expandir", SCRIPT)

    def test_the_script_accepts_only_a_trailing_star_and_safe_characters(self) -> None:
        self.assertIn(r'^[A-Za-z0-9@_./+-]+\*?$', SCRIPT)

    def test_help_and_doc_document_the_prefix(self) -> None:
        self.assertIn("@barte/*", SCRIPT)
        for term in ("@barte/*", "github.com/barte-ai-services/*", "prefixo"):
            with self.subTest(term=term):
                self.assertIn(term, DOC)


class FixedClock(datetime):
    """A datetime whose now() is 23:30 UTC on 2020-01-01, the last hour of that day in UTC."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> FixedClock:
        return cls(2020, 1, 1, 23, 30, tzinfo=timezone.utc).astimezone(tz)


class TheDayIsTheUtcDay(unittest.TestCase):
    def test_an_exception_reviewed_on_the_utc_day_is_valid_through_its_end_in_utc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(dependency_audit, "datetime", FixedClock):
            res, exc = Path(tmp) / "osv.json", Path(tmp) / "exceptions.txt"
            res.write_text(json.dumps(HIGH), encoding="utf-8")
            exc.write_text("CVE-2020-8203 | motivo | 2020-01-01\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                code = dependency_audit.main(["--results", str(res), "--exceptions", str(exc)])
        self.assertEqual(code, 0)


class ScriptPins(unittest.TestCase):
    def test_the_download_has_a_connect_and_a_total_timeout(self) -> None:
        self.assertIn("--connect-timeout 10 --max-time 300", SCRIPT)
        self.assertIn("--retry", SCRIPT)

    def test_script_exists_and_is_strict_bash(self) -> None:
        self.assertTrue(SCRIPT, "dependency-audit.sh missing")
        self.assertTrue(SCRIPT.startswith("#!/usr/bin/env bash"))
        self.assertIn("set -euo pipefail", SCRIPT)

    def test_osv_scanner_version_is_pinned(self) -> None:
        self.assertRegex(SCRIPT, r'(?m)^OSV_SCANNER_VERSION="\d+\.\d+\.\d+"$')

    def test_a_sha256_is_pinned_for_each_platform(self) -> None:
        for platform in ("linux_amd64", "linux_arm64", "darwin_amd64", "darwin_arm64"):
            with self.subTest(platform=platform):
                self.assertRegex(SCRIPT, rf"(?m)^\s*{platform}\)\s+OSV_SHA256=\"[0-9a-f]{{64}}\" ;;")

    def test_download_comes_from_the_release_of_the_pinned_version(self) -> None:
        self.assertIn("https://github.com/google/osv-scanner/releases/download/v${OSV_SCANNER_VERSION}/", SCRIPT)

    def test_the_checksum_is_verified_on_every_use(self) -> None:
        self.assertIn("sha256sum", SCRIPT)
        self.assertRegex(SCRIPT, r"verify_binary")

    def test_the_callers_osv_scanner_config_cannot_bypass_the_exceptions(self) -> None:
        self.assertIn("--config", SCRIPT)

    def test_the_scan_does_not_hide_vulnerabilities(self) -> None:
        self.assertIn("--all-vulns", SCRIPT)

    def test_only_the_workflows_own_checkout_at_the_root_is_pruned(self) -> None:
        self.assertIn('-path "$root/.dependency-audit"', SCRIPT)
        self.assertNotIn("-name .dependency-audit", SCRIPT)

    def test_help_documents_the_one_excluded_checkout(self) -> None:
        usage = re.search(r"<<'USAGE'\n(.*?)\nUSAGE\n", SCRIPT, re.S)
        self.assertIsNotNone(usage)
        text = usage.group(1) if usage else ""
        self.assertTrue("DIR/.dependency-audit" in text and "aninhado" in text, "help sem a exclusao do checkout")

    def test_the_doc_documents_the_one_excluded_checkout(self) -> None:
        self.assertTrue(".dependency-audit" in DOC and "aninhado" in DOC, "doc sem a exclusao do checkout")


ADR = read_text(REPO / "docs" / "architecture" / "decisions" / "0001-auditoria-envia-ao-osv-so-pacotes-publicos.md")


class DecisionRecord(unittest.TestCase):
    def test_the_adr_0001_exists_with_context_decision_and_consequences(self) -> None:
        self.assertTrue(ADR, "ADR 0001 ausente")
        for heading in ("## Contexto", "## Decisão", "## Consequências"):
            with self.subTest(heading=heading):
                self.assertIn(heading, ADR)

    def test_the_adr_says_what_is_sent_and_what_is_filtered(self) -> None:
        for term in ("api.osv.dev", "nomes e versões", "pacotes privados", "antes da consulta"):
            with self.subTest(term=term):
                self.assertIn(term, ADR)

    def test_the_doc_cites_the_adr(self) -> None:
        self.assertIn("architecture/decisions/0001-auditoria-envia-ao-osv-so-pacotes-publicos.md", DOC)


class WorkflowContract(unittest.TestCase):
    def test_workflow_exists(self) -> None:
        self.assertTrue(WORKFLOW, "dependency-audit.yml missing")

    def test_it_is_a_reusable_workflow(self) -> None:
        self.assertRegex(WORKFLOW, r"(?m)^on:\n  workflow_call:")
        for name in ("exceptions", "private-packages", "working-directory"):
            with self.subTest(input=name):
                self.assertRegex(WORKFLOW, rf"(?m)^      {name}:")

    def test_every_action_is_pinned_by_a_40_hex_sha_with_its_tag(self) -> None:
        uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S.*)$", WORKFLOW)
        self.assertTrue(uses)
        for line in uses:
            with self.subTest(uses=line):
                self.assertRegex(line, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")

    def test_permissions_are_contents_read_and_nothing_else(self) -> None:
        blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .+\n)+)", WORKFLOW)
        self.assertGreaterEqual(len(blocks), 2, "top level and job level")
        for _, body in blocks:
            self.assertEqual(body.strip(), "contents: read")
        self.assertNotRegex(WORKFLOW, r"(?m)^\s*permissions:\s*write-all")

    def test_it_uses_no_secret(self) -> None:
        self.assertNotRegex(WORKFLOW, r"(?i)secrets")
        self.assertNotIn("id-token", WORKFLOW)

    def test_every_checkout_drops_the_credentials(self) -> None:
        self.assertIn("actions/checkout@", WORKFLOW)
        steps = re.split(r"(?m)^\s+- ", WORKFLOW)
        for step in steps:
            if "actions/checkout@" in step:
                with self.subTest(step=step.splitlines()[0]):
                    self.assertIn("persist-credentials: false", step)

    def test_every_job_has_a_timeout(self) -> None:
        jobs_block = WORKFLOW.split("\njobs:\n", 1)[1]
        bodies = re.split(r"(?m)^  [\w-]+:\n", jobs_block)[1:]
        self.assertTrue(bodies)
        for body in bodies:
            with self.subTest(job=body.splitlines()[0]):
                self.assertIn("timeout-minutes:", body)

    def test_no_expression_is_interpolated_inside_a_run(self) -> None:
        for match in re.finditer(r"(?ms)^\s+run:\s*[|>]?-?\s*\n?(.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", WORKFLOW):
            with self.subTest(run=match.group(1)[:40]):
                self.assertNotIn("${{", match.group(1))

    def test_it_runs_the_script_of_this_repository_at_the_commit_the_caller_pinned(self) -> None:
        self.assertIn("job.workflow_sha", WORKFLOW)
        self.assertIn("job.workflow_repository", WORKFLOW)
        self.assertIn(".github/scripts/dependency-audit.sh", WORKFLOW)

    def test_it_writes_the_step_summary(self) -> None:
        self.assertIn("GITHUB_STEP_SUMMARY", WORKFLOW)

    def test_header_shows_the_activation_pinned_by_sha(self) -> None:
        self.assertIn("Ativação no repo chamador", WORKFLOW)
        self.assertRegex(WORKFLOW, r"barte-ai-services/\.github/\.github/workflows/dependency-audit\.yml@<sha>")


if __name__ == "__main__":
    unittest.main()
