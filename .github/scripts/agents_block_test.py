"""The managed blocks of AGENTS.md (barte-ai-services/.github#77, plan #78): the script and the two reusable workflows.

Offline and stdlib only.

    python3 -m unittest discover -s .github/scripts -p agents_block_test.py -v
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import re
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import agents_block  # noqa: E402  (after the path insert)

CHECK = (REPO / ".github" / "workflows" / "agents-block-check.yml")
SYNC = (REPO / ".github" / "workflows" / "agents-sync.yml")
CHECK_TEXT = CHECK.read_text(encoding="utf-8") if CHECK.exists() else ""
SYNC_TEXT = SYNC.read_text(encoding="utf-8") if SYNC.exists() else ""

SOURCE = "<!-- barte:ontology:start -->\n## A ontologia manda\n\nTexto atual.\n<!-- barte:ontology:end -->\n"
STALE = "<!-- barte:ontology:start -->\n## A ontologia manda\n\nTexto antigo.\n<!-- barte:ontology:end -->\n"
HANDBOOK = "<!-- barte:handbook:start -->\n## Handbook\n<!-- barte:handbook:end -->\n"


@contextlib.contextmanager
def workdir() -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = agents_block.main(list(argv))
    return code, out.getvalue()


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = workdir()
        self.dir = self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)
        (self.dir / "agents").mkdir()
        self.source = self.dir / "agents" / "ontology-block.md"
        self.source.write_text(SOURCE, encoding="utf-8")
        self.file = self.dir / "AGENTS.md"

    def check(self) -> tuple[int, str]:
        return run("check", "--block", "ontology", "--file", str(self.file), "--source", str(self.source))

    def sync(self) -> tuple[int, str]:
        return run("sync", "--blocks-dir", str(self.dir / "agents"), "--file", str(self.file))


class CheckOntology(Fixture):
    def test_AC1_a_file_without_the_block_fails_and_says_how_to_fix_it(self) -> None:
        """#77/AC-1: a caller AGENTS.md without the ontology block fails."""
        self.file.write_text("# AGENTS.md\n\nNada aqui.\n", encoding="utf-8")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("::error file=", out)
        self.assertIn("no ontology block", out)
        self.assertIn("agents-sync", out)

    def test_AC1_a_missing_file_fails(self) -> None:
        """#77/AC-1: a caller without the instruction file fails."""
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("does not exist", out)

    def test_AC1_a_stale_block_fails_and_shows_the_diff(self) -> None:
        """#77/AC-1: a stale ontology block fails."""
        self.file.write_text("# AGENTS.md\n\n" + STALE, encoding="utf-8")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("stale", out)
        self.assertIn("-Texto antigo.", out)
        self.assertIn("+Texto atual.", out)

    def test_AC1_a_block_equal_to_the_source_passes(self) -> None:
        """#77/AC-1: a block equal to the source passes."""
        self.file.write_text("# AGENTS.md\n\n" + SOURCE + "\nresto\n", encoding="utf-8")
        code, out = self.check()
        self.assertEqual(code, 0)
        self.assertIn("current", out)
        self.assertNotIn("::error", out)

    def test_the_other_block_does_not_satisfy_the_check(self) -> None:
        """#77/AC-1: the handbook block is not the ontology block."""
        self.file.write_text(HANDBOOK, encoding="utf-8")
        code, _ = self.check()
        self.assertEqual(code, 1)

    def test_a_source_without_the_block_is_an_error_of_the_source_not_of_the_caller(self) -> None:
        self.source.write_text("sem marcadores\n", encoding="utf-8")
        self.file.write_text(SOURCE, encoding="utf-8")
        code, out = self.check()
        self.assertEqual(code, 2)
        self.assertIn("source", out)


class ErrorExit(Fixture):
    def test_AC1_a_marker_in_an_error_message_is_not_mangled(self) -> None:
        """#77/AC-1: the message data escapes only what a workflow command needs, so the marker stays readable."""
        self.source.write_text("<!-- barte:ontology:start -->\nsem fim\n", encoding="utf-8")
        code, out = self.check()
        self.assertEqual(code, 2)
        self.assertIn("`<!-- barte:ontology:end -->`", out)
        self.assertNotIn("%3A", out)

    def test_AC1_a_message_cannot_start_another_workflow_command(self) -> None:
        """#77/AC-1: a newline in a message is escaped, so no line of the log starts with `::`."""
        self.assertEqual(agents_block.escape_message("a\r\nb::c%"), "a%0D%0Ab::c%25")

    def test_the_error_carries_a_reason_the_script_wrote(self) -> None:
        error = agents_block.BlockError("the source x has no ontology block")
        self.assertEqual(error.reason, "the source x has no ontology block")

    def test_an_unreadable_source_shows_the_errno_name_and_not_the_system_text(self) -> None:
        for source in (self.dir / "missing.md", self.dir):
            with self.subTest(source=source.name):
                code, out = run("check", "--block", "ontology", "--file", str(self.file), "--source", str(source))
                self.assertEqual(code, 2)
                self.assertNotIn("No such file", out)
                self.assertNotIn("Is a directory", out)
                self.assertRegex(out, r"E[A-Z]+")

    def test_a_bad_name_message_does_not_echo_text_that_can_start_a_command(self) -> None:
        code, out = run("check", "--block", "x\n::error::pwn", "--file", "AGENTS.md", "--source", "x")
        self.assertEqual(code, 2)
        self.assertTrue(all(not line.startswith("::error::pwn") for line in out.splitlines()))


class SyncBlocks(Fixture):
    def test_AC2_a_stale_block_is_rewritten_equal_to_the_source_and_the_change_is_reported(self) -> None:
        """#77/AC-2: sync on a stale block rewrites it equal to the source and reports the change."""
        self.file.write_text("# AGENTS.md\n\nantes\n\n" + STALE + "\ndepois\n", encoding="utf-8")
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("changed", out)
        text = self.file.read_text(encoding="utf-8")
        self.assertEqual(agents_block.extract_block(text, "ontology"), SOURCE.rstrip("\n"))
        self.assertTrue(text.startswith("# AGENTS.md\n\nantes\n\n"))
        self.assertTrue(text.endswith("\ndepois\n"))
        self.assertEqual(self.check()[0], 0)

    def test_AC2_a_block_already_equal_changes_nothing_and_says_so(self) -> None:
        """#77/AC-2: sync on an equal block does nothing."""
        original = "# AGENTS.md\n\n" + SOURCE + "\nresto\n"
        self.file.write_text(original, encoding="utf-8")
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("no change", out)
        self.assertEqual(self.file.read_text(encoding="utf-8"), original)

    def test_AC2_a_second_run_changes_nothing(self) -> None:
        """#77/AC-2: sync is idempotent."""
        self.file.write_text(STALE, encoding="utf-8")
        self.assertIn("changed", self.sync()[1])
        after_first = self.file.read_text(encoding="utf-8")
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("no change", out)
        self.assertEqual(self.file.read_text(encoding="utf-8"), after_first)

    def test_a_missing_block_is_appended_at_the_end(self) -> None:
        self.file.write_text("# AGENTS.md\n\nTexto do repositório.\n", encoding="utf-8")
        self.sync()
        text = self.file.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# AGENTS.md\n\nTexto do repositório.\n"))
        self.assertTrue(text.endswith(SOURCE))
        self.assertEqual(self.check()[0], 0)

    def test_a_missing_file_is_created_with_the_blocks(self) -> None:
        code, out = self.sync()
        self.assertEqual(code, 0)
        self.assertIn("changed", out)
        self.assertEqual(self.file.read_text(encoding="utf-8"), SOURCE)

    def test_every_block_of_the_folder_is_synced_and_only_the_blocks_of_the_folder(self) -> None:
        (self.dir / "agents" / "handbook-block.md").write_text(HANDBOOK, encoding="utf-8")
        (self.dir / "agents" / "README.md").write_text("não é um bloco\n", encoding="utf-8")
        self.file.write_text("# AGENTS.md\n\n" + STALE, encoding="utf-8")
        self.sync()
        text = self.file.read_text(encoding="utf-8")
        self.assertIn("Texto atual.", text)
        self.assertNotIn("Texto antigo.", text)
        self.assertIn("<!-- barte:handbook:start -->", text)
        self.assertNotIn("não é um bloco", text)

    def test_text_outside_the_blocks_is_never_touched(self) -> None:
        prose = "# AGENTS.md\n\nRegra do repositório que ninguém sincroniza.\n"
        self.file.write_text(prose + "\n" + STALE, encoding="utf-8")
        self.sync()
        self.assertTrue(self.file.read_text(encoding="utf-8").startswith(prose))


class UnusableFile(Fixture):
    def test_check_on_a_file_that_is_not_utf8_exits_2_naming_the_file(self) -> None:
        self.file.write_bytes(b"\xff\xfe")
        code, out = self.check()
        self.assertEqual(code, 2)
        self.assertIn(str(self.file), out)
        self.assertIn("not UTF-8", out)
        self.assertNotIn("block name", out)

    def test_sync_on_a_file_that_is_not_utf8_exits_2_naming_the_file(self) -> None:
        self.file.write_bytes(b"\xff\xfe")
        code, out = self.sync()
        self.assertEqual(code, 2)
        self.assertIn(str(self.file), out)
        self.assertIn("not UTF-8", out)

    def test_a_source_that_is_not_utf8_exits_2_naming_the_source(self) -> None:
        self.source.write_bytes(b"\xff\xfe")
        self.file.write_text(STALE, encoding="utf-8")
        code, out = self.check()
        self.assertEqual(code, 2)
        self.assertIn(str(self.source), out)
        self.assertNotIn("block name", out)

    def test_a_file_that_is_a_directory_exits_2_without_a_traceback(self) -> None:
        self.file.mkdir()
        for code, out in (self.check(), self.sync()):
            with self.subTest(out=out):
                self.assertEqual(code, 2)
                self.assertIn(str(self.file), out)


class AgentsBlocksDocText(unittest.TestCase):
    def test_no_colon_does_a_commas_job_in_the_prose(self) -> None:
        text = (REPO / "docs" / "agents-blocks.md").read_text(encoding="utf-8")
        self.assertNotIn("O script é outra coisa:", text)


class BlockName(unittest.TestCase):
    def test_a_name_outside_the_pattern_is_refused(self) -> None:
        for name in ("Ontology", "a b", "../x", "x;y", "", "a\nb", "a.b"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    agents_block.validate_name(name)

    def test_a_name_in_the_pattern_is_accepted(self) -> None:
        for name in ("handbook", "ontology", "a-b-1"):
            with self.subTest(name=name):
                self.assertEqual(agents_block.validate_name(name), name)

    def test_the_cli_refuses_a_bad_name_with_exit_2(self) -> None:
        code, out = run("check", "--block", "../x", "--file", "AGENTS.md", "--source", "x")
        self.assertEqual(code, 2)
        self.assertIn("block name", out)

    def test_a_name_cannot_start_a_workflow_command_in_the_log(self) -> None:
        code, out = run("check", "--block", "x\n::error::pwn", "--file", "AGENTS.md", "--source", "x")
        self.assertEqual(code, 2)
        self.assertNotIn("\n::error::pwn", out)


class OntologyBlockText(unittest.TestCase):
    BLOCK = (REPO / "agents" / "ontology-block.md")

    def text(self) -> str:
        self.assertTrue(self.BLOCK.exists(), "agents/ontology-block.md missing")
        return self.BLOCK.read_text(encoding="utf-8")

    OUTSIDE_NAMES = frozenset({
        "e7f6c39a056e50f764f4f79eded4e46e55383b36dfd7cf36432be8861282f851",
        "c21b962e71f1969d6aea8af9083cc2ec3267ac9c32939d88368ab876f514624d",
        "dfb316701857783dac69a14d1fe3fd60cff21d56e830baf7f0e3871bd73eee39",
        "7d3194f79e645c42e4396dda38be04766810ec6a00d00aced3ffc2a0a1f1a9ef",
        "bbdefa2950f49882f295b1285d4fa9dec45fc4144bfb07ee6acc68762d12c2e3",
        "9fbf261b62c1d7c00db73afb81dd97fdf20b3442e36e338cb9359b856a03bdc8",
        "cbc62794911ff31b2864ecd3dbbbee7ebcb7ea41c5a42e2cba377f3cfdb42811",
        "7d1507284a5757cac6b62708a4ef00bfc5d695256489cb704f12b4b9e6255df2",
        "3ccbd9105a45d8fcd4a0101c6532c599f6f59cfa4d4ce378792f547a869a4bea",
        "7a9c94a8c201bcc22857e49fae92628458cbe2648ab0d3d747d7ed656ca20eb2",
    })  # #77/AC-3: sha256 of lowercase word tokens, so this file does not carry the names it forbids

    def test_AC3_the_block_cites_no_person_or_company_outside_barte(self) -> None:
        """#77/AC-3: the block names no person or company outside Barte."""
        for word in sorted(set(re.findall(r"[a-z0-9]+", self.text().lower()))):
            with self.subTest(word_hash=hashlib.sha256(word.encode()).hexdigest()[:8]):
                self.assertNotIn(hashlib.sha256(word.encode()).hexdigest(), self.OUTSIDE_NAMES)

    def test_AC3_the_only_organisation_named_is_the_barte_one(self) -> None:
        """#77/AC-3: every repository and image the block names is under barte-ai-services."""
        text = self.text()
        owners = re.findall(r"(?:github\.com|ghcr\.io)/([\w.-]+)/", text)
        for name in owners:
            with self.subTest(owner=name):
                self.assertEqual(name, "barte-ai-services")

    def test_the_block_is_one_managed_block_with_both_markers(self) -> None:
        text = self.text()
        self.assertEqual(agents_block.extract_block(text, "ontology"), text.rstrip("\n"))

    def test_the_block_says_what_the_issue_asks(self) -> None:
        text = self.text()
        for needle in (
            "barte-ai-services/platform-ontology",
            ".ontology/version.yml",
            ".ontology/index.json",
            ".ontology/surfaces.yml",
            "barte-ontology",
            "reading-the-ontology",
            "extending-the-ontology",
            "conforming-to-the-ontology",
            "ontology-conformance",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)

    def test_the_block_has_no_dash_punctuation(self) -> None:
        text = self.text()
        self.assertNotIn("—", text)
        self.assertNotIn("–", text)


class CheckWorkflowContract(unittest.TestCase):
    def test_it_is_a_reusable_workflow_with_block_and_file(self) -> None:
        self.assertTrue(CHECK_TEXT, "agents-block-check.yml missing")
        self.assertRegex(CHECK_TEXT, r"(?m)^on:\n  workflow_call:")
        self.assertRegex(CHECK_TEXT, r"(?s)      block:\n.*?required: true")
        self.assertRegex(CHECK_TEXT, r"(?s)      file:\n.*?default: AGENTS\.md")

    def test_every_action_is_pinned_by_a_40_hex_sha_with_its_tag(self) -> None:
        uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S.*)$", CHECK_TEXT)
        self.assertTrue(uses)
        for line in uses:
            with self.subTest(uses=line):
                self.assertRegex(line, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")

    def test_every_checkout_drops_the_credentials(self) -> None:
        steps = [s for s in re.split(r"(?m)^\s+- ", CHECK_TEXT) if "actions/checkout@" in s]
        self.assertTrue(steps)
        for step in steps:
            with self.subTest(step=step.splitlines()[0]):
                self.assertIn("persist-credentials: false", step)

    def test_permissions_are_contents_read_and_nothing_else(self) -> None:
        blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .+\n)+)", CHECK_TEXT)
        self.assertTrue(blocks)
        for _, body in blocks:
            self.assertEqual([line.strip() for line in body.strip().splitlines()], ["contents: read"])

    def test_no_input_is_interpolated_inside_a_run(self) -> None:
        for match in re.finditer(r"(?ms)^\s+run:\s*[|>]?-?\s*\n?(.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", CHECK_TEXT):
            with self.subTest(run=match.group(1)[:40]):
                self.assertNotIn("${{", match.group(1))

    def test_inputs_reach_the_shell_through_env(self) -> None:
        for name in ("block", "file"):
            lines = [x for x in CHECK_TEXT.splitlines() if f"inputs.{name} " in x and "description" not in x]
            self.assertTrue(lines, name)
            for line in lines:
                with self.subTest(line=line.strip()):
                    self.assertRegex(line, r"^\s+(?:[A-Z_]+|sparse-checkout): \$\{\{ inputs\.")

    def test_the_block_name_is_validated_before_it_is_used(self) -> None:
        self.assertIn("^[a-z0-9-]+$", CHECK_TEXT)
        self.assertLess(CHECK_TEXT.index("^[a-z0-9-]+$"), CHECK_TEXT.index("python3 .agents-script"))

    def test_the_script_comes_at_the_sha_of_the_running_workflow_and_the_blocks_from_main(self) -> None:
        self.assertIn("barte-ai-services/.github", CHECK_TEXT)
        self.assertRegex(CHECK_TEXT, r"repository: \$\{\{ job\.workflow_repository \}\}\n\s+ref: \$\{\{ job\.workflow_sha \}\}")
        self.assertRegex(CHECK_TEXT, r"(?s)ref: main\n\s+path: \.agents-blocks\n\s+sparse-checkout: agents\n")
        self.assertRegex(CHECK_TEXT, r"agents_block\.py check\s+\\\s+--block")
        self.assertNotRegex(CHECK_TEXT, r"(?s)ref: main.{0,200}agents_block\.py\n\s+persist")

    def test_the_activation_comment_pins_the_uses_by_sha(self) -> None:
        self.assertRegex(CHECK_TEXT, r"agents-block-check\.yml@<sha> # <")
        self.assertNotIn("agents-block-check.yml@main", CHECK_TEXT)

    def test_it_has_a_job_timeout_and_the_activation_comment(self) -> None:
        self.assertIn("timeout-minutes:", CHECK_TEXT)
        self.assertIn("Ativação no repo chamador", CHECK_TEXT)


class SyncWorkflowContract(unittest.TestCase):
    PR_ACTION = "peter-evans/create-pull-request@3ffccacd46053766916f087ce41d627c0b8cf2d1 # v8.1.3"

    def test_it_is_a_reusable_workflow_with_file_and_an_optional_org_token(self) -> None:
        self.assertTrue(SYNC_TEXT, "agents-sync.yml missing")
        self.assertRegex(SYNC_TEXT, r"(?m)^on:\n  workflow_call:")
        self.assertRegex(SYNC_TEXT, r"(?s)      file:\n.*?default: AGENTS\.md")
        self.assertRegex(SYNC_TEXT, r"(?s)    secrets:\n      ORG_TOKEN:\n.*?required: false")

    def test_every_action_is_pinned_by_a_40_hex_sha_with_its_tag(self) -> None:
        uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S.*)$", SYNC_TEXT)
        self.assertTrue(uses)
        for line in uses:
            with self.subTest(uses=line):
                self.assertRegex(line, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")

    def test_the_pull_request_action_is_the_one_pinned_by_sha(self) -> None:
        self.assertIn(self.PR_ACTION, SYNC_TEXT)

    def test_every_checkout_drops_the_credentials(self) -> None:
        steps = [s for s in re.split(r"(?m)^\s+- ", SYNC_TEXT) if "actions/checkout@" in s]
        self.assertTrue(steps)
        for step in steps:
            with self.subTest(step=step.splitlines()[0]):
                self.assertIn("persist-credentials: false", step)

    def test_write_permissions_are_only_contents_and_pull_requests_at_job_level(self) -> None:
        top = re.search(r"(?m)^permissions:\n((?:  .+\n)+)", SYNC_TEXT)
        self.assertIsNotNone(top)
        self.assertEqual([x.strip() for x in top.group(1).strip().splitlines()], ["contents: read"])
        job = re.search(r"(?m)^    permissions:\n((?:      .+\n)+)", SYNC_TEXT)
        self.assertIsNotNone(job)
        self.assertEqual(sorted(x.strip() for x in job.group(1).strip().splitlines()), ["contents: write", "pull-requests: write"])
        self.assertNotRegex(SYNC_TEXT, r"(?m)^\s*permissions:\s*write-all")

    def test_no_input_is_interpolated_inside_a_run(self) -> None:
        for match in re.finditer(r"(?ms)^\s+run:\s*[|>]?-?\s*\n?(.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", SYNC_TEXT):
            with self.subTest(run=match.group(1)[:40]):
                self.assertNotIn("${{", match.group(1))

    def test_a_pull_request_opens_only_when_something_changed(self) -> None:
        self.assertRegex(SYNC_TEXT, r"agents_block\.py sync\s+\\\s+--blocks-dir")
        self.assertRegex(SYNC_TEXT, r"(?s)create-pull-request@.*?\n")
        self.assertIn("agents_block.py", SYNC_TEXT)

    def test_the_script_comes_at_the_sha_of_the_running_workflow_and_the_blocks_from_main(self) -> None:
        self.assertRegex(SYNC_TEXT, r"repository: \$\{\{ job\.workflow_repository \}\}\n\s+ref: \$\{\{ job\.workflow_sha \}\}")
        self.assertRegex(SYNC_TEXT, r"(?s)ref: main\n\s+path: \.agents-blocks\n\s+sparse-checkout: agents\n")
        self.assertNotRegex(SYNC_TEXT, r"(?s)ref: main.{0,200}agents_block\.py\n\s+persist")

    def test_the_activation_comment_pins_the_uses_by_sha(self) -> None:
        self.assertRegex(SYNC_TEXT, r"agents-sync\.yml@<sha> # <")
        self.assertNotIn("agents-sync.yml@main", SYNC_TEXT)

    def test_the_token_falls_back_to_the_job_token(self) -> None:
        self.assertIn("secrets.ORG_TOKEN || github.token", SYNC_TEXT)

    def test_it_has_a_job_timeout_and_the_activation_comment(self) -> None:
        self.assertIn("timeout-minutes:", SYNC_TEXT)
        self.assertIn("Ativação no repo chamador", SYNC_TEXT)


if __name__ == "__main__":
    unittest.main()
