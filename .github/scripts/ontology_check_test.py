"""The ontology check of the project layers (barte-ai-services/platform-ontology#69): the script and the reusable workflow.

Offline: the reader is a fake committed in ontology-check-fake/, driven by a fake.json in each project folder.

    python3 -m unittest .github/scripts/ontology_check_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import ontology_check  # noqa: E402  (after the path insert)

Json = dict[str, Any]

FAKE = HERE / "ontology-check-fake" / "platform-ontology"
DIGEST = "a" * 64
IMAGE = f"ghcr.io/barte-ai-services/platform-ontology:0.4.0@sha256:{DIGEST}"
WORKFLOW = (REPO / ".github" / "workflows" / "ontology-check.yml").read_text(encoding="utf-8") if (REPO / ".github" / "workflows" / "ontology-check.yml").exists() else ""
DOC = (REPO / "docs" / "ontology-check.md").read_text(encoding="utf-8") if (REPO / "docs" / "ontology-check.md").exists() else ""

PROBLEM: Json = {"file": "projects/b/layer.yaml", "path": "spec.rules[0].assert", "rule": "expr-grammar", "message": "construto fora da gramática"}


def construct_counts(**counts: int) -> Json:
    names = ("or", "and", "not", "compare", "arithmetic", "literal", "path", "self", "count", "sum", "last", "member", "group")
    return {name: counts.get(name, 0) for name in names}


def budget(layer: str, **fields: Json) -> Json:
    empty = {"expressions": 0, "constructs": construct_counts()}
    return {layer: {name: fields.get(name, empty) for name in ("assert", "when", "where", "formula")}}


PASSING_BUDGET = budget("a", **{"assert": {"expressions": 4, "constructs": construct_counts(path=3, compare=1)}})


class Project:
    """A temp workspace with project folders, each with its fake.json."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def add(self, name: str, check: Json | None = None, budget_out: Json | None = None) -> None:
        folder = self.root / "projects" / name
        folder.mkdir(parents=True)
        fixture = {"check": check or {"exit": 0, "stdout": []}, "budget": {"exit": 0, "stdout": budget_out or {}}}
        (folder / "fake.json").write_text(json.dumps(fixture), encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = Project(self.root)
        self.summary = self.root / "summary.md"
        self.log = self.root / "calls.log"
        patched = mock_env({"FAKE_LOG": str(self.log)})
        patched.__enter__()
        self.addCleanup(patched.__exit__, None, None, None)

    def run_script(self, *extra: str, projects: str = "projects/*", no_budget: bool = False, odd_help: bool = False) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {"FAKE_NO_BUDGET": "1"} if no_budget else {}
        env |= {"FAKE_ODD_HELP": "1"} if odd_help else {}
        with mock_env(env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ontology_check.main(
                ["run", "--reader", str(FAKE), "--ontology", "/ontology", "--projects", projects, "--summary", str(self.summary), *extra],
                root=self.root,
            )
        return code, out.getvalue(), err.getvalue()

    def summary_text(self) -> str:
        return self.summary.read_text(encoding="utf-8") if self.summary.exists() else ""

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []


@contextlib.contextmanager
def mock_env(values: dict[str, str]) -> Iterator[None]:
    saved = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


class PassingProject(Base):
    def test_budget_table_lists_only_constructs_used(self) -> None:
        # platform-ontology/#67/AC-6: a passing project shows the budget as a table layer x field
        self.workspace.add("a", budget_out=PASSING_BUDGET)
        code, out, _ = self.run_script()
        self.assertEqual(code, 0)
        text = self.summary_text()
        self.assertIn("| Camada | Campo | Expressões | Construtos |", text)
        self.assertIn("| a | assert | 4 | compare 1, path 3 |", text)
        self.assertIn("| a | formula | 0 | — |", text)
        self.assertNotIn("arithmetic 0", text)
        self.assertNotIn("path 0", text)
        self.assertIn("a", out)

    def test_the_reader_is_called_with_the_project_as_top_and_its_folder_as_extra(self) -> None:
        # platform-ontology/#67/AC-6: the check runs with the reader of the image, one call per project
        self.workspace.add("a", budget_out=PASSING_BUDGET)
        self.workspace.add("c", budget_out=budget("c"))
        self.run_script()
        self.assertEqual(self.calls(), ["check a", "budget a", "check c", "budget c"])

    def test_the_summary_says_the_project_passed(self) -> None:
        self.workspace.add("a", budget_out=PASSING_BUDGET)
        self.run_script()
        self.assertRegex(self.summary_text(), r"(?m)^### a: aprovado")


class FailingProject(Base):
    def setUp(self) -> None:
        super().setUp()
        self.workspace.add("a", budget_out=PASSING_BUDGET)
        self.workspace.add("b", check={"exit": 1, "stdout": [PROBLEM], "stderr": "aviso do leitor"})
        self.workspace.add("c", budget_out=budget("c"))

    def test_a_failing_project_fails_the_job_at_the_end_and_the_others_still_run(self) -> None:
        # platform-ontology/#67/AC-6: one failing project does not stop the others
        code, _, _ = self.run_script()
        self.assertEqual(code, 1)
        self.assertEqual(self.calls(), ["check a", "budget a", "check b", "check c", "budget c"])
        self.assertNotIn("aviso do leitor", self.summary_text())

    def test_the_problems_go_to_the_summary_with_rule_file_path_and_message(self) -> None:
        # platform-ontology/#67/AC-6: the problems are in the job summary
        self.run_script()
        text = self.summary_text()
        self.assertIn("| Regra | Arquivo | Caminho | Mensagem |", text)
        self.assertIn("| expr-grammar | projects/b/layer.yaml | spec.rules[0].assert | construto fora da gramática |", text)
        self.assertRegex(text, r"(?m)^### b: reprovado")

    def test_a_failing_project_has_no_budget_table(self) -> None:
        self.run_script()
        self.assertNotIn("budget b", self.calls())

    def test_a_reader_exit_2_fails_the_project(self) -> None:
        (self.root / "projects" / "b" / "fake.json").write_text(json.dumps({"check": {"exit": 2, "stdout": ""}}), encoding="utf-8")
        code, _, _ = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("código 2", self.summary_text())

    def test_exit_1_without_listed_problems_fails_the_project(self) -> None:
        (self.root / "projects" / "b" / "fake.json").write_text(json.dumps({"check": {"exit": 1, "stdout": []}}), encoding="utf-8")
        code, _, _ = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("sem listar problemas", self.summary_text())

    def test_a_budget_that_fails_in_the_reader_fails_the_project(self) -> None:
        fixture = {"check": {"exit": 0, "stdout": []}, "budget": {"exit": 1, "stdout": "x"}}
        (self.root / "projects" / "b" / "fake.json").write_text(json.dumps(fixture), encoding="utf-8")
        code, _, _ = self.run_script()
        self.assertEqual(code, 1)
        text = self.summary_text()
        self.assertRegex(text, r"(?m)^### b: reprovado")
        self.assertIn("o `budget` do leitor falhou", text)

    def test_unparseable_output_fails_the_project(self) -> None:
        (self.root / "projects" / "b" / "fake.json").write_text(json.dumps({"check": {"exit": 0, "stdout": "not json"}}), encoding="utf-8")
        code, _, _ = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("ilegível", self.summary_text())


class ReaderWithoutBudget(Base):
    def test_a_warning_line_and_no_failure(self) -> None:
        # platform-ontology/#67/AC-6: a reader with no `budget` warns in the summary and the job does not fail for it
        self.workspace.add("a")
        code, _, _ = self.run_script(no_budget=True)
        self.assertEqual(code, 0)
        text = self.summary_text()
        self.assertEqual(text.count("Aviso"), 1)
        self.assertIn("ADR-0003", text)
        self.assertIn("`budget`", text)
        self.assertNotIn("| Camada |", text)

    def test_the_warning_is_one_line_for_many_projects(self) -> None:
        self.workspace.add("a")
        self.workspace.add("b")
        self.run_script(no_budget=True)
        self.assertEqual(self.summary_text().count("Aviso"), 1)

    def test_a_failing_project_still_fails_without_budget(self) -> None:
        self.workspace.add("a", check={"exit": 1, "stdout": [PROBLEM]})
        code, _, _ = self.run_script(no_budget=True)
        self.assertEqual(code, 1)

    def test_a_budget_help_that_fails_in_another_way_is_an_error(self) -> None:
        self.workspace.add("a")
        code, _, err = self.run_script(odd_help=True)
        self.assertEqual(code, 2)
        self.assertIn("código: 3", err)


class Projects(Base):
    def test_a_glob_that_matches_no_folder_is_an_error(self) -> None:
        code, _, err = self.run_script(projects="projects/*")
        self.assertEqual(code, 2)
        self.assertIn("nenhuma pasta", err)

    def test_files_matched_by_the_glob_are_not_projects(self) -> None:
        (self.root / "projects").mkdir()
        (self.root / "projects" / "README.md").write_text("x", encoding="utf-8")
        code, _, err = self.run_script()
        self.assertEqual(code, 2)
        self.assertIn("nenhuma pasta", err)

    def test_an_absolute_glob_is_refused(self) -> None:
        code, _, err = self.run_script(projects="/etc/*")
        self.assertEqual(code, 2)
        self.assertIn("absoluto", err)

    def test_a_glob_with_dotdot_is_refused(self) -> None:
        code, _, err = self.run_script(projects="../*")
        self.assertEqual(code, 2)
        self.assertIn("..", err)

    def test_projects_run_in_sorted_order(self) -> None:
        for name in ("zeta", "alfa", "meio"):
            self.workspace.add(name, budget_out=budget(name))
        self.run_script()
        self.assertEqual([c for c in self.calls() if c.startswith("check")], ["check alfa", "check meio", "check zeta"])

    def test_the_ontology_must_be_absolute_without_dotdot(self) -> None:
        self.workspace.add("a")
        for bad in ("ontology", "/ontology/../etc"):
            with self.subTest(ontology=bad):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = ontology_check.main(["run", "--reader", str(FAKE), "--ontology", bad, "--projects", "projects/*"], root=self.root)
                self.assertEqual(code, 2)


class Escaping(Base):
    def test_table_cells_escape_pipes_newlines_and_angle_brackets(self) -> None:
        nasty = {"file": "a|b.yaml", "path": "x\ny", "rule": "r", "message": "<script>alert(1)</script> | & done"}
        self.workspace.add("a", check={"exit": 1, "stdout": [nasty]})
        self.run_script()
        text = self.summary_text()
        self.assertIn("a\\|b.yaml", text)
        self.assertIn("x y", text)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; \\| &amp; done", text)

    def test_a_project_folder_name_cannot_start_a_workflow_command_in_the_log(self) -> None:
        for name in ("x\n::error::boom", "::error::boom"):
            with self.subTest(name=name):
                self.workspace.add(name, budget_out=budget("x"))
                _, out, _ = self.run_script()
                self.assertNotRegex(out, r"(?m)^::")
                self.assertEqual(len(out.splitlines()), 1)
                self.workspace.root.joinpath("projects", name, "fake.json").unlink()
                self.workspace.root.joinpath("projects", name).rmdir()

    def test_a_project_name_cannot_inject_html(self) -> None:
        self.workspace.add("<b>x", budget_out=budget("x"))
        self.run_script()
        self.assertNotIn("<b>", self.summary_text())


class ImageIsPinnedByDigest(unittest.TestCase):
    def image(self, value: str) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = ontology_check.main(["image", value])
        return code, err.getvalue()

    def test_an_image_with_a_digest_is_accepted(self) -> None:
        # platform-ontology/#67/AC-6: the reader comes from an image pinned by digest
        self.assertEqual(self.image(IMAGE)[0], 0)

    def test_an_image_without_a_digest_is_refused(self) -> None:
        # platform-ontology/#67/AC-6
        for value in ("ghcr.io/barte-ai-services/platform-ontology:0.4.0", "ghcr.io/barte-ai-services/platform-ontology:latest", ""):
            with self.subTest(image=value):
                code, err = self.image(value)
                self.assertEqual(code, 2)
                self.assertIn("@sha256:", err)

    def test_a_digest_of_the_wrong_length_or_case_is_refused(self) -> None:
        # platform-ontology/#67/AC-6
        for digest in ("a" * 63, "a" * 65, "A" * 64, "g" * 64):
            with self.subTest(digest=digest):
                self.assertEqual(self.image(f"ghcr.io/x/y:1@sha256:{digest}")[0], 2)

    def test_a_digest_that_is_not_at_the_end_is_refused(self) -> None:
        self.assertEqual(self.image(f"ghcr.io/x/y@sha256:{DIGEST} --privileged")[0], 2)
        self.assertEqual(self.image(f"ghcr.io/x/y@sha256:{DIGEST}\n")[0], 2)

    def test_a_refused_value_cannot_start_a_workflow_command_in_the_error(self) -> None:
        for bad in (f"ghcr.io/x/y\n::error::boom@sha256:{DIGEST}\n", "ghcr.io/x/y\r\n::warning::boom"):
            with self.subTest(image=bad):
                code, err = self.image(bad)
                self.assertEqual(code, 2)
                self.assertEqual(len(err.splitlines()), 1)
                self.assertTrue(err.startswith("::error::"))

    def test_the_python_version_is_a_plain_version(self) -> None:
        for good in ("3.12", "3.13"):
            self.assertEqual(ontology_check.main(["python", good]), 0)
        with contextlib.redirect_stderr(io.StringIO()):
            for bad in ("3", "3.12; ls", "", " 3.12"):
                with self.subTest(python=bad):
                    self.assertEqual(ontology_check.main(["python", bad]), 2)
            with self.assertRaises(SystemExit) as option:
                ontology_check.main(["python", "--index-url=x"])
            self.assertEqual(option.exception.code, 2)

    def test_the_ontology_folder_of_the_image_is_absolute_without_dotdot(self) -> None:
        self.assertEqual(ontology_check.main(["ontology", "/ontology"]), 0)
        with contextlib.redirect_stderr(io.StringIO()):
            for bad in ("ontology", "/a/../b", ""):
                with self.subTest(ontology=bad):
                    self.assertEqual(ontology_check.main(["ontology", bad]), 2)


class Fake(unittest.TestCase):
    def test_the_fake_reader_is_executable(self) -> None:
        self.assertTrue(os.access(FAKE, os.X_OK))


class WorkflowContract(unittest.TestCase):
    def test_workflow_exists(self) -> None:
        self.assertTrue(WORKFLOW, "ontology-check.yml missing")

    def test_it_is_a_reusable_workflow_with_its_inputs(self) -> None:
        # platform-ontology/#67/AC-6: a reusable workflow
        self.assertRegex(WORKFLOW, r"(?m)^on:\n  workflow_call:")
        for name in ("image", "projects", "ontology", "python"):
            with self.subTest(input=name):
                self.assertRegex(WORKFLOW, rf"(?m)^      {name}:")
        self.assertRegex(WORKFLOW, r'(?s)      image:\n.*?required: true')

    def test_every_action_is_pinned_by_a_40_hex_sha_with_its_tag(self) -> None:
        uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S.*)$", WORKFLOW)
        self.assertTrue(uses)
        for line in uses:
            with self.subTest(uses=line):
                self.assertRegex(line, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")

    def test_permissions_are_contents_and_packages_read_and_nothing_else(self) -> None:
        blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .+\n)+)", WORKFLOW)
        self.assertGreaterEqual(len(blocks), 2, "top level and job level")
        for _, body in blocks:
            self.assertEqual(sorted(line.strip() for line in body.strip().splitlines()), ["contents: read", "packages: read"])
        self.assertNotRegex(WORKFLOW, r"(?m)^\s*permissions:\s*write-all")
        self.assertNotIn("id-token", WORKFLOW)

    def test_the_registry_token_goes_in_by_stdin(self) -> None:
        self.assertIn("--password-stdin", WORKFLOW)
        self.assertRegex(WORKFLOW, r"REGISTRY_TOKEN: \$\{\{ github\.token \}\}")
        self.assertNotIn("secrets.", WORKFLOW)
        self.assertNotRegex(WORKFLOW, r"docker login[^\n]*(-p |--password )")

    def test_every_checkout_drops_the_credentials(self) -> None:
        steps = [step for step in re.split(r"(?m)^\s+- ", WORKFLOW) if "actions/checkout@" in step]
        self.assertEqual(len(steps), 2)
        for step in steps:
            with self.subTest(step=step.splitlines()[0]):
                self.assertIn("persist-credentials: false", step)

    def test_every_job_has_a_timeout(self) -> None:
        jobs_block = WORKFLOW.split("\njobs:\n", 1)[1]
        bodies = re.split(r"(?m)^  [\w-]+:\n", jobs_block)[1:]
        self.assertTrue(bodies)
        for body in bodies:
            with self.subTest(job=body.splitlines()[0]):
                self.assertIn("timeout-minutes:", body)

    def test_no_input_is_interpolated_inside_a_run(self) -> None:
        for match in re.finditer(r"(?ms)^\s+run:\s*[|>]?-?\s*\n?(.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", WORKFLOW):
            with self.subTest(run=match.group(1)[:40]):
                self.assertNotIn("${{", match.group(1))
                self.assertNotIn("inputs.", match.group(1))

    def test_inputs_reach_the_shell_through_env(self) -> None:
        for name in ("image", "projects", "ontology", "python"):
            with self.subTest(input=name):
                self.assertRegex(WORKFLOW, rf"\$\{{\{{ inputs\.{name} \}}\}}")
                lines = [line for line in WORKFLOW.splitlines() if f"inputs.{name} " in line and "description" not in line]
                for line in lines:
                    self.assertRegex(line, r"^\s+[A-Z_]+: \$\{\{ inputs\.")

    def test_it_runs_the_script_of_this_repository_at_the_commit_the_caller_pinned(self) -> None:
        self.assertIn("job.workflow_sha", WORKFLOW)
        self.assertIn("job.workflow_repository", WORKFLOW)
        self.assertIn("path: .ontology-check", WORKFLOW)
        self.assertIn(".github/scripts/ontology_check.py", WORKFLOW)

    def test_the_image_is_refused_before_the_login(self) -> None:
        # platform-ontology/#67/AC-6: an image without a digest is refused before anything runs
        self.assertIn('"$script" image "$IMAGE"', WORKFLOW)
        self.assertLess(WORKFLOW.index('"$script" image "$IMAGE"'), WORKFLOW.index("docker login", WORKFLOW.index("\njobs:")))

    def test_setup_uv_pins_the_uv_version(self) -> None:
        # platform-ontology/#69: the uv that installs the reader is pinned like the one of the platform-ontology release
        step = WORKFLOW.split("astral-sh/setup-uv@", 1)[1].split("\n      - ", 1)[0]
        self.assertRegex(step, r'(?m)^\s+version: "\d+\.\d+\.\d+"$')

    def test_the_container_is_removed_even_on_failure(self) -> None:
        self.assertRegex(WORKFLOW, r"trap '[^']*docker rm[^']*' EXIT")

    def test_the_reader_is_installed_with_hashes_and_the_summary_is_written(self) -> None:
        # platform-ontology/#67/AC-6: the budget goes to the job summary
        self.assertIn("--require-hashes", WORKFLOW)
        self.assertIn("--no-deps", WORKFLOW)
        self.assertIn("GITHUB_STEP_SUMMARY", WORKFLOW)

    def test_header_shows_the_activation_pinned_by_sha(self) -> None:
        self.assertIn("Activation in the calling repository", WORKFLOW)
        self.assertRegex(WORKFLOW, r"barte-ai-services/\.github/\.github/workflows/ontology-check\.yml@<sha>")


class Docs(unittest.TestCase):
    def test_the_doc_exists_and_cites_the_adr(self) -> None:
        self.assertTrue(DOC, "docs/ontology-check.md missing")
        self.assertIn("0003-ontology-expressions-have-a-closed-grammar.md", DOC)
        self.assertIn("ontology-check.yml@<sha>", DOC)

    def test_the_content_rules(self) -> None:
        for text in (WORKFLOW, DOC, (HERE / "ontology_check.py").read_text(encoding="utf-8") if (HERE / "ontology_check.py").exists() else ""):
            self.assertNotIn("AWS", text)
            self.assertNotRegex(text, r"(?i)\bclientes?\b")


if __name__ == "__main__":
    unittest.main()
