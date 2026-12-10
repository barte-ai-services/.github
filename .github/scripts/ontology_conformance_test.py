"""The ontology conformance check of a component (barte-ai-services/.github#79, plan #80): the script and the reusable workflow.

Offline: the registry is a fake injected into the script, and the cases of ontology-conformance-cases/ are the same
fixtures the barte-forge hook runs.

    python3 -m unittest discover -s .github/scripts -p ontology_conformance_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import ontology_conformance as oc  # noqa: E402  (after the path insert)

Json = dict[str, Any]

CASES = HERE / "ontology-conformance-cases"
DIGEST = "a" * 64
IMAGE = f"ghcr.io/barte-ai-services/platform-ontology:0.4.0@sha256:{DIGEST}"
WORKFLOW_PATH = REPO / ".github" / "workflows" / "ontology-conformance.yml"
WORKFLOW = WORKFLOW_PATH.read_text(encoding="utf-8") if WORKFLOW_PATH.exists() else ""
SCRIPTS_TEST = (REPO / ".github" / "workflows" / "scripts-test.yml").read_text(encoding="utf-8")
DOC_PATH = REPO / "docs" / "ontology-conformance.md"
DOC = DOC_PATH.read_text(encoding="utf-8") if DOC_PATH.exists() else ""

SURFACES = """apiVersion: barte.ai/v1
kind: OntologySurfaces
surfaces:
  - name: auth-v0
    kind: frozen            # superfície v0: não ganha conceito novo
    paths: [packages/config/src/schema.ts]
    concept: 'type:\\s*z\\.literal\\('   # a linha que introduz um conceito
    instead: schemas/gatekeeper/v1/auth.schema.json
    why: "ADR-0100: tipo de autenticação novo nasce no auth.schema.json v1"
  - name: auth-v1
    kind: derived           # superfície que deriva da ontologia
    paths: ['schemas/gatekeeper/v1/*.schema.json']
    concept: '"const":\\s*"'
"""

INDEX: Json = {
    "version": "0.4.0",
    "digest": f"sha256:{DIGEST}",
    "objects": ["core.connection", "core.credential", "finance.invoice"],
    "connectors": ["finance.banking-btg"],
    "clades": ["finance"],
}


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = oc.main(argv)
    return code, out.getvalue(), err.getvalue()


@contextlib.contextmanager
def tree(files: dict[str, str]) -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        yield root


class MinimalYaml(unittest.TestCase):
    def test_a_map_with_plain_quoted_and_int_scalars(self) -> None:
        data = oc.parse_yaml("image: ghcr.io/x/y:1.0.0@sha256:abc\nmax_lag: 1\nname: 'a b'\nother: \"c d\"\nflag: true\n")
        self.assertEqual(data, {"image": "ghcr.io/x/y:1.0.0@sha256:abc", "max_lag": 1, "name": "a b", "other": "c d", "flag": True})

    def test_a_trailing_comment_is_dropped_after_every_kind_of_value(self) -> None:
        data = oc.parse_yaml("a: 1   # one\nb: plain # two\nc: 'q # not a comment' # three\nd: [x, y]   # four\ne: \"a # b\"  # five\n")
        self.assertEqual(data, {"a": 1, "b": "plain", "c": "q # not a comment", "d": ["x", "y"], "e": "a # b"})

    def test_a_hash_inside_a_plain_scalar_without_a_space_stays(self) -> None:
        self.assertEqual(oc.parse_yaml("url: a#b\n"), {"url": "a#b"})

    def test_single_quotes_keep_backslashes_raw(self) -> None:
        self.assertEqual(oc.parse_yaml("c: 'type:\\s*z\\.literal\\('\n"), {"c": "type:\\s*z\\.literal\\("})

    def test_single_quotes_double_the_quote_to_escape_it(self) -> None:
        self.assertEqual(oc.parse_yaml("c: 'it''s'\n"), {"c": "it's"})

    def test_a_flow_list_splits_on_commas_outside_quotes(self) -> None:
        data = oc.parse_yaml("paths: [a/b.ts, 'c, d.ts', \"e.ts\"]\nempty: []\n")
        self.assertEqual(data, {"paths": ["a/b.ts", "c, d.ts", "e.ts"], "empty": []})

    def test_a_list_of_maps_and_a_nested_map(self) -> None:
        text = "top:\n  inner: 1\nitems:\n  - name: a\n    paths: [x]\n  - name: b\n    kind: k\nplain:\n  - one\n  - two\n"
        self.assertEqual(
            oc.parse_yaml(text),
            {"top": {"inner": 1}, "items": [{"name": "a", "paths": ["x"]}, {"name": "b", "kind": "k"}], "plain": ["one", "two"]},
        )

    def test_blank_lines_and_comment_lines_are_ignored(self) -> None:
        self.assertEqual(oc.parse_yaml("# head\n\na: 1\n\n  # indented comment\nb: 2\n"), {"a": 1, "b": 2})

    def test_the_contract_example_reads_as_the_surfaces(self) -> None:
        data = oc.parse_yaml(SURFACES)
        self.assertEqual(data["kind"], "OntologySurfaces")
        frozen, derived = data["surfaces"]
        self.assertEqual(frozen["concept"], "type:\\s*z\\.literal\\(")
        self.assertEqual(frozen["paths"], ["packages/config/src/schema.ts"])
        self.assertEqual(frozen["why"], "ADR-0100: tipo de autenticação novo nasce no auth.schema.json v1")
        self.assertEqual(derived["concept"], '"const":\\s*"')

    def test_a_line_that_is_not_in_the_subset_is_an_error(self) -> None:
        with self.assertRaises(oc.InputError):
            oc.parse_yaml("a: 1\n  - stray\n")
        with self.assertRaises(oc.InputError):
            oc.parse_yaml("just a line\n")

    def test_the_version_file_gives_the_image_and_the_lag(self) -> None:
        pin = oc.read_version(f"image: {IMAGE}\nmax_lag: 2   # minor\n")
        self.assertEqual((pin.image, pin.max_lag), (IMAGE, 2))
        self.assertEqual(oc.read_version(f"image: {IMAGE}\n").max_lag, 0)


class Surfaces(unittest.TestCase):
    def test_the_surfaces_are_typed(self) -> None:
        surfaces = oc.read_surfaces(SURFACES)
        self.assertEqual([(s.name, s.kind) for s in surfaces], [("auth-v0", "frozen"), ("auth-v1", "derived")])
        self.assertEqual(surfaces[0].instead, "schemas/gatekeeper/v1/auth.schema.json")

    def test_an_unknown_kind_or_a_bad_regex_is_an_input_error(self) -> None:
        with self.assertRaises(oc.InputError):
            oc.read_surfaces("surfaces:\n  - name: a\n    kind: odd\n    paths: [x]\n    concept: 'y'\n")
        with self.assertRaises(oc.InputError):
            oc.read_surfaces("surfaces:\n  - name: a\n    kind: frozen\n    paths: [x]\n    concept: '('\n")

    def test_a_frozen_surface_without_instead_is_an_input_error(self) -> None:
        with self.assertRaises(oc.InputError):
            oc.read_surfaces("surfaces:\n  - name: a\n    kind: frozen\n    paths: [x]\n    concept: 'y'\n")


class ImageIndex(unittest.TestCase):
    FILES = {
        "core/connection.yaml": "kind: Layer\nspec:\n  objects:\n    connection:\n      fields: {}\n    credential:  # secret\n      fields: {}\n  other:\n    ignored: 1\n",
        "finance/invoice.yaml": "spec:\n  objects:\n    invoice:\n      a: 1\n    'ledger-entry':\n      a: 1\n",
        "finance/connectors/banking-btg.yaml": "kind: Connector\nspec:\n  x: 1\n",
        "commerce/order.yaml": "spec:\n  objects:\n    order: {}\n",
        "README.md": "ignored",
    }

    def test_objects_connectors_and_clades_are_listed_sorted_and_prefixed(self) -> None:
        # #79/AC-3: the index is generated from the folder of the pinned image
        with tree(self.FILES) as root:
            index = oc.generate_index(root, IMAGE)
        self.assertEqual(index["version"], "0.4.0")
        self.assertEqual(index["digest"], f"sha256:{DIGEST}")
        self.assertEqual(
            index["objects"],
            ["commerce.order", "core.connection", "core.credential", "finance.invoice", "finance.ledger-entry"],
        )
        self.assertEqual(index["connectors"], ["finance.banking-btg"])
        self.assertEqual(index["clades"], ["commerce", "finance"])

    def test_the_text_is_indent_2_with_a_final_newline(self) -> None:
        text = oc.dump_index(INDEX)
        self.assertTrue(text.endswith("}\n"))
        self.assertIn('\n  "version": "0.4.0",\n', text)
        self.assertEqual(json.loads(text), INDEX)

    def test_the_index_subcommand_writes_the_file(self) -> None:
        with tree(self.FILES) as root:
            target = root / "out.json"
            code, _, _ = run(["index", "--ontology", str(root), "--image", IMAGE, "--output", str(target)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["objects"][0], "commerce.order")

    def test_an_image_without_digest_is_refused(self) -> None:
        with tree(self.FILES) as root:
            code, _, err = run(["index", "--ontology", str(root), "--image", "ghcr.io/x/y:0.4.0"])
        self.assertEqual(code, 2)
        self.assertIn("digest", err)


class AddedLines(unittest.TestCase):
    DIFF = (
        "diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n"
        "@@ -1,2 +1,3 @@\n keep\n+added one\n keep2\n"
        "@@ -10,2 +11,3 @@ ctx\n x\n-gone\n+added two\n+added three\n"
        "diff --git a/n.ts b/n.ts\nnew file mode 100644\n--- /dev/null\n+++ b/n.ts\n@@ -0,0 +1,2 @@\n+l1\n+l2\n"
        "diff --git a/d.ts b/d.ts\n--- a/d.ts\n+++ /dev/null\n@@ -1 +0,0 @@\n-bye\n"
    )

    def test_the_added_lines_carry_the_line_number_of_the_new_file(self) -> None:
        added = oc.added_lines(self.DIFF)
        self.assertEqual(added["a.ts"], [(2, "added one"), (12, "added two"), (13, "added three")])
        self.assertEqual(added["n.ts"], [(1, "l1"), (2, "l2")])
        self.assertNotIn("d.ts", added)

    def test_a_zero_context_hunk_header_without_counts(self) -> None:
        added = oc.added_lines("+++ b/a.ts\n@@ -3 +4 @@\n+x\n")
        self.assertEqual(added["a.ts"], [(4, "x")])

    def test_a_line_that_starts_with_plusplus_inside_a_hunk_is_still_added(self) -> None:
        added = oc.added_lines("+++ b/a.ts\n@@ -1 +1,2 @@\n ctx\n+++ y\n")
        self.assertEqual(added["a.ts"], [(2, "++ y")])


class QuotedPaths(unittest.TestCase):
    """A path with non-ASCII characters must still meet the surface globs."""

    def test_a_c_quoted_header_is_decoded(self) -> None:
        added = oc.added_lines('+++ "b/schemas/gatekeeper/v1/aut\\303\\252.schema.json"\n@@ -0,0 +1 @@\n+x\n')
        self.assertEqual(list(added), ["schemas/gatekeeper/v1/autê.schema.json"])

    def test_git_is_asked_not_to_quote_paths(self) -> None:
        calls: list[list[str]] = []
        oc.git_diff("b" * 40, "c" * 40, Path("."), lambda args, cwd: calls.append(args) or "")
        self.assertEqual(calls[0][:2], ["-c", "core.quotePath=false"])

    def test_a_non_ascii_path_under_a_surface_glob_is_refused(self) -> None:
        # #79/AC-2, through real git
        path = "schemas/gatekeeper/v1/autê.schema.json"
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            git = lambda *a: subprocess.run(  # noqa: E731
                ["git", "-C", name, "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *a],
                capture_output=True, text=True, check=True,
            ).stdout.strip()
            git("init", "-q", "-b", "main")
            (root / ".ontology").mkdir()
            (root / ".ontology/surfaces.yml").write_text(SURFACES, encoding="utf-8")
            (root / ".ontology/index.json").write_text(oc.dump_index(INDEX), encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "base")
            base = git("rev-parse", "HEAD")
            (root / path).parent.mkdir(parents=True)
            (root / path).write_text('{\n  "const": "oauth_device"\n}\n', encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "head")
            head = git("rev-parse", "HEAD")
            (root / "generated.json").write_text(oc.dump_index(INDEX), encoding="utf-8")
            code, out, _ = run(["diff", "--root", name, "--base", base, "--head", head, "--generated-index", str(root / "generated.json")])
        self.assertEqual(code, 1)
        self.assertIn("autê.schema.json", out)


class UndecodableFiles(unittest.TestCase):
    LATIN1 = b'{\n  "x-ontology": "core.credential",\n  "const": "caf\xe9"\n}\n'

    def test_a_latin1_schema_file_is_still_judged(self) -> None:
        # #79/AC-2: the concept still matches; the file does not crash the check
        path = "schemas/gatekeeper/v1/auth.schema.json"
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / path).parent.mkdir(parents=True)
            (root / path).write_bytes(self.LATIN1.replace(b"core.credential", b"core.nothing"))
            diff = f"+++ b/{path}\n@@ -0,0 +3 @@\n+  \"const\": \"caf\"\n"
            refusals = oc.check_diff(oc.read_surfaces(SURFACES), diff, INDEX, root)
        self.assertEqual(len(refusals), 1)
        self.assertIn("core.nothing", refusals[0].message)

    def test_an_index_that_is_not_utf8_exits_2_with_an_annotation(self) -> None:
        with tree({".ontology/surfaces.yml": SURFACES, "generated.json": oc.dump_index(INDEX), "change.diff": ""}) as root:
            (root / ".ontology/index.json").write_bytes(b'{"version": "caf\xe9"}')
            code, _, err = run(["diff", "--root", str(root), "--diff", str(root / "change.diff"), "--generated-index", str(root / "generated.json")])
        self.assertEqual(code, 2)
        self.assertIn("::error", err)


class Frozen(unittest.TestCase):
    def check(self, diff: str, files: dict[str, str]) -> list[oc.Refusal]:
        with tree(files) as root:
            return oc.check_diff(oc.read_surfaces(SURFACES), diff, INDEX, root)

    DIFF = "+++ b/packages/config/src/schema.ts\n@@ -1 +1,2 @@\n ctx\n+  type: z.literal('oauth_device'),\n"

    def test_an_added_concept_on_a_frozen_surface_is_refused_with_instead_and_why(self) -> None:
        # #79/AC-1
        refusals = self.check(self.DIFF, {"packages/config/src/schema.ts": "ctx\n  type: z.literal('oauth_device'),\n"})
        self.assertEqual(len(refusals), 1)
        self.assertEqual((refusals[0].file, refusals[0].line, refusals[0].surface), ("packages/config/src/schema.ts", 2, "auth-v0"))
        self.assertEqual(
            refusals[0].message,
            "packages/config/src/schema.ts:2 superfície auth-v0 é v0 e não ganha conceito novo. "
            "Faça em schemas/gatekeeper/v1/auth.schema.json. "
            "Motivo: ADR-0100: tipo de autenticação novo nasce no auth.schema.json v1. "
            "Se o conceito não existe na ontologia, ele nasce primeiro no barte-ai-services/platform-ontology "
            "(skill extending-the-ontology).",
        )

    def test_a_line_that_does_not_match_the_concept_passes(self) -> None:
        # #79/AC-1
        diff = "+++ b/packages/config/src/schema.ts\n@@ -1 +1,2 @@\n ctx\n+  label: z.string(),\n"
        self.assertEqual(self.check(diff, {"packages/config/src/schema.ts": "ctx\n  label: z.string(),\n"}), [])

    def test_a_file_outside_the_paths_passes(self) -> None:
        # #79/AC-1
        diff = "+++ b/docs/a.md\n@@ -1 +1,2 @@\n ctx\n+  type: z.literal('x'),\n"
        self.assertEqual(self.check(diff, {"docs/a.md": "ctx\n  type: z.literal('x'),\n"}), [])


class Derived(unittest.TestCase):
    PATH = "schemas/gatekeeper/v1/auth.schema.json"

    def check(self, lines: list[str], added: int, extra: Json | None = None) -> list[oc.Refusal]:
        content = "\n".join(lines) + "\n"
        diff = f"+++ b/{self.PATH}\n@@ -0,0 +{added},1 @@\n+{lines[added - 1]}\n"
        index = {**INDEX, **(extra or {})}
        with tree({self.PATH: content}) as root:
            return oc.check_diff(oc.read_surfaces(SURFACES), diff, index, root)

    def test_a_concept_without_a_reference_is_refused_and_says_the_reference_is_missing(self) -> None:
        # #79/AC-2
        refusals = self.check(['  "const": "oauth_device"'], 1)
        self.assertEqual(len(refusals), 1)
        self.assertIn("x-ontology", refusals[0].message)
        self.assertIn(f"{self.PATH}:1 superfície auth-v1", refusals[0].message)

    def test_a_reference_to_an_object_the_index_lacks_is_refused_naming_the_object(self) -> None:
        # #79/AC-2
        refusals = self.check(['  "x-ontology": "core.nothing",', '  "const": "oauth_device"'], 2)
        self.assertEqual(len(refusals), 1)
        self.assertIn("core.nothing", refusals[0].message)
        self.assertIn("0.4.0", refusals[0].message)

    def test_one_unknown_reference_beside_a_valid_one_is_still_refused_naming_it(self) -> None:
        # #79/AC-2: a valid reference in the window does not launder an unknown one
        lines = ['  "x-ontology": "core.credential",', '  "x-ontology": "core.nothing",', '  "const": "oauth_device"']
        refusals = self.check(lines, 3)
        self.assertEqual(len(refusals), 1)
        self.assertIn("core.nothing", refusals[0].message)
        self.assertNotIn("core.credential", refusals[0].message)

    def test_a_reference_to_an_object_of_the_index_passes(self) -> None:
        # #79/AC-2
        self.assertEqual(self.check(['  "x-ontology": "core.credential",', '  "const": "oauth_device"'], 2), [])

    def test_a_reference_to_a_connector_passes(self) -> None:
        # #79/AC-2
        self.assertEqual(self.check(['  "ontology": "finance.banking-btg",', '  "const": "x"'], 2), [])

    def test_the_reference_may_come_after_the_concept(self) -> None:
        # #79/AC-2
        self.assertEqual(self.check(['  "const": "x"', '  "x-ontology": "core.credential"'], 1), [])

    def test_the_reference_may_sit_five_lines_away_and_not_six(self) -> None:
        # #79/AC-2
        pad = ["  filler"] * 4
        near = ['  "x-ontology": "core.credential"', *pad, '  "const": "x"']
        far = ['  "x-ontology": "core.credential"', *pad, "  filler", '  "const": "x"']
        self.assertEqual(self.check(near, len(near)), [])
        self.assertEqual(len(self.check(far, len(far))), 1)

    def test_a_yaml_style_reference_is_read(self) -> None:
        # #79/AC-2
        self.assertEqual(self.check(["x-ontology: core.credential", '  "const": "x"'], 2), [])

    def test_only_the_added_lines_are_checked(self) -> None:
        # #79/AC-2: a concept already in the file, not in the diff, is not refused
        content = '  "const": "old"\n  "other": 1\n'
        diff = f"+++ b/{self.PATH}\n@@ -1 +2,1 @@\n+  \"other\": 1\n"
        with tree({self.PATH: content}) as root:
            self.assertEqual(oc.check_diff(oc.read_surfaces(SURFACES), diff, INDEX, root), [])


class Cases(unittest.TestCase):
    def test_the_six_cases_of_the_brief_exist(self) -> None:
        names = {path.name for path in CASES.iterdir() if path.is_dir()}
        self.assertGreaterEqual(
            names,
            {"frozen-oauth-v0", "frozen-unrelated-line", "derived-no-ref", "derived-unknown-object", "derived-good-ref", "outside-surfaces"},
        )

    def test_every_case_has_the_verdict_and_the_messages_it_expects(self) -> None:
        # #79/AC-1, #79/AC-2: the same cases the barte-forge hook runs
        cases = sorted(path for path in CASES.iterdir() if path.is_dir())
        self.assertTrue(cases)
        for case in cases:
            with self.subTest(case=case.name):
                expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
                refusals = oc.check_case(case)
                self.assertEqual("deny" if refusals else "allow", expected["verdict"])
                text = "\n".join(refusal.message for refusal in refusals)
                for fragment in expected["contains"]:
                    self.assertIn(fragment, text)

    def test_the_diff_subcommand_takes_a_case(self) -> None:
        # #79/AC-1
        code, out, _ = run(["diff", "--case", str(CASES / "frozen-oauth-v0")])
        self.assertEqual(code, 1)
        self.assertIn("auth.schema.json", out)
        code, out, _ = run(["diff", "--case", str(CASES / "derived-good-ref")])
        self.assertEqual(code, 0)

    def test_the_case_diff_is_built_from_before_to_after(self) -> None:
        diff = oc.case_diff(CASES / "frozen-oauth-v0")
        self.assertIn("+++ b/packages/config/src/schema.ts", diff)
        self.assertIn("+  type: z.literal('oauth_device'),", diff)


class DiffCommand(unittest.TestCase):
    DIFF = "+++ b/packages/config/src/schema.ts\n@@ -1 +1,2 @@\n ctx\n+  type: z.literal('oauth_device'),\n"
    SCHEMA = "ctx\n  type: z.literal('oauth_device'),\n"

    def files(self, index: Json | None = None) -> dict[str, str]:
        return {
            ".ontology/surfaces.yml": SURFACES,
            ".ontology/index.json": oc.dump_index(index or INDEX),
            "packages/config/src/schema.ts": self.SCHEMA,
            "generated.json": oc.dump_index(INDEX),
            "change.diff": self.DIFF,
        }

    def argv(self, root: Path, *extra: str) -> list[str]:
        return ["diff", "--root", str(root), "--diff", str(root / "change.diff"), "--generated-index", str(root / "generated.json"), *extra]

    def test_a_refusal_fails_the_command_and_the_summary_lists_file_line_surface_instead_and_why(self) -> None:
        # #79/AC-1
        with tree(self.files()) as root:
            code, out, _ = run(self.argv(root, "--summary", str(root / "summary.md")))
            summary = (root / "summary.md").read_text(encoding="utf-8")
        self.assertEqual(code, 1)
        self.assertIn("auth.schema.json", out)
        for piece in ("packages/config/src/schema.ts", "2", "auth-v0", "schemas/gatekeeper/v1/auth.schema.json", "ADR-0100"):
            self.assertIn(piece, summary)

    def test_a_clean_diff_passes_and_the_summary_says_so(self) -> None:
        with tree({**self.files(), "change.diff": "+++ b/README.md\n@@ -1 +1,2 @@\n x\n+y\n"}) as root:
            code, _, _ = run(self.argv(root, "--summary", str(root / "summary.md")))
            summary = (root / "summary.md").read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("Nenhuma", summary)

    def test_an_index_that_does_not_match_the_generated_one_fails(self) -> None:
        # #79/AC-3
        stale = {**INDEX, "objects": [*INDEX["objects"][:-1]], "version": "0.3.0"}
        with tree({**self.files(stale), "change.diff": ""}) as root:
            code, out, _ = run(self.argv(root))
        self.assertEqual(code, 1)
        self.assertIn(".ontology/index.json", out)
        self.assertIn("finance.invoice", out)

    def test_an_index_that_matches_the_generated_one_passes(self) -> None:
        # #79/AC-3
        with tree({**self.files(), "change.diff": ""}) as root:
            code, _, _ = run(self.argv(root))
        self.assertEqual(code, 0)

    def test_a_missing_index_fails(self) -> None:
        # #79/AC-3
        files = self.files()
        del files[".ontology/index.json"]
        with tree(files) as root:
            code, out, _ = run(self.argv(root))
        self.assertEqual(code, 1)
        self.assertIn("index.json", out)

    def test_a_repository_without_surfaces_fails_with_how_to_install(self) -> None:
        # #79/AC-5
        with tree({"generated.json": oc.dump_index(INDEX), "change.diff": ""}) as root:
            code, out, _ = run(self.argv(root, "--summary", str(root / "summary.md")))
            summary = (root / "summary.md").read_text(encoding="utf-8")
        self.assertEqual(code, 1)
        for text in (out, summary):
            self.assertIn(".ontology/surfaces.yml", text)
            self.assertIn("docs/ontology-conformance.md", text)
            self.assertIn("version.yml", text)

    def test_the_diff_can_come_from_two_commits(self) -> None:
        # #79/AC-1: the workflow gives base and head, the script asks git
        with tree(self.files()) as root:
            calls: list[list[str]] = []

            def fake_git(args: list[str], cwd: Path) -> str:
                calls.append(args)
                return self.DIFF

            diff = oc.git_diff("b" * 40, "c" * 40, Path("."), fake_git)
        self.assertEqual(diff, self.DIFF)
        self.assertEqual(calls[0][2:5], ["diff", "--unified=0", "--no-color"])
        self.assertEqual(calls[0][-1], f"{'b' * 40}...{'c' * 40}")

    def test_a_failure_of_git_says_the_first_line_of_its_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(oc.InputError) as caught:
                oc.default_git(["diff", "--unified=0", "HEAD"], Path(empty))
        self.assertIn("Not a git repository", caught.exception.annotation())
        self.assertNotIn("\\n", caught.exception.annotation())

    def test_a_base_that_is_not_a_sha_is_refused(self) -> None:
        with self.assertRaises(oc.InputError):
            oc.git_diff("--output=x", "c" * 40, Path("."), lambda args, cwd: "")

    def test_a_latin1_file_in_a_real_git_diff_is_refused_without_a_traceback(self) -> None:
        # #80: git's output is decoded as utf-8 with replacement, so a latin-1 schema file cannot crash the check
        def git(root: Path, *args: str) -> str:
            done = subprocess.run(  # noqa: S603, S607
                ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                capture_output=True, check=True,
            )
            return done.stdout.decode("utf-8").strip()

        with tree({".ontology/surfaces.yml": SURFACES, ".ontology/index.json": oc.dump_index(INDEX), "generated.json": oc.dump_index(INDEX)}) as root:
            git(root, "init", "-q")
            git(root, "add", ".ontology")
            git(root, "commit", "-q", "-m", "base")
            base = git(root, "rev-parse", "HEAD")
            schema = root / "schemas/gatekeeper/v1/auth.schema.json"
            schema.parent.mkdir(parents=True)
            schema.write_bytes(b'{\n  "const": "caf\xe9"\n}\n')
            git(root, "add", "schemas")
            git(root, "commit", "-q", "-m", "head")
            head = git(root, "rev-parse", "HEAD")
            code, out, err = run(["diff", "--root", str(root), "--base", base, "--head", head, "--generated-index", str(root / "generated.json")])
        self.assertEqual(code, 1)
        self.assertIn("Falta a referência", out)
        self.assertNotIn("Traceback", out + err)


LOOSE_SURFACES = SURFACES.replace("'type:\\s*z\\.literal\\('", "'never-matches-anything'")


class SurfacesFromTheBase(unittest.TestCase):
    """#79/AC-1: a PR cannot loosen the frozen surface in the same change that breaks it."""

    def git(self, root: Path, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
            capture_output=True, text=True, check=True,
        )  # noqa: S603, S607
        return done.stdout.strip()

    def repository(self, root: Path, base_surfaces: str | None) -> tuple[str, str]:
        self.git(root, "init", "-q", "-b", "main")
        (root / ".ontology").mkdir()
        (root / "packages/config/src").mkdir(parents=True)
        (root / ".ontology/index.json").write_text(oc.dump_index(INDEX), encoding="utf-8")
        (root / "packages/config/src/schema.ts").write_text("ctx\n", encoding="utf-8")
        if base_surfaces is not None:
            (root / ".ontology/surfaces.yml").write_text(base_surfaces, encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-q", "-m", "base")
        base = self.git(root, "rev-parse", "HEAD")
        (root / ".ontology/surfaces.yml").write_text(LOOSE_SURFACES, encoding="utf-8")
        (root / "packages/config/src/schema.ts").write_text("ctx\n  type: z.literal('oauth_device'),\n", encoding="utf-8")
        self.git(root, "add", "-A")
        self.git(root, "commit", "-q", "-m", "head")
        return base, self.git(root, "rev-parse", "HEAD")

    def run_diff(self, root: Path, base: str, head: str, *extra: str) -> int:
        (root / "generated.json").write_text(oc.dump_index(INDEX), encoding="utf-8")
        code, _, _ = run(["diff", "--root", str(root), "--base", base, "--head", head, "--generated-index", str(root / "generated.json"), *extra])
        return code

    def test_the_surfaces_of_the_base_judge_the_change_that_loosens_them(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            base, head = self.repository(root, SURFACES)
            from_base = self.run_diff(root, base, head, "--surfaces-from-base")
            from_head = self.run_diff(root, base, head)
        self.assertEqual(from_base, 1)
        self.assertEqual(from_head, 0)

    def test_a_base_that_is_not_a_sha_never_reaches_git_from_the_surfaces_reader(self) -> None:
        calls: list[list[str]] = []
        args = oc.parser().parse_args(["diff", "--base=--output=x", "--head", "c" * 40, "--surfaces-from-base"])
        with self.assertRaises(oc.InputError):
            oc.contract_surfaces(args, ".ontology", lambda argv, cwd: calls.append(argv) or "")
        self.assertEqual(calls, [])

    def test_a_base_without_surfaces_falls_back_to_the_head_of_the_installing_pr(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            base, head = self.repository(root, None)
            code = self.run_diff(root, base, head, "--surfaces-from-base")
        self.assertEqual(code, 0)

    def diff_with_summary(self, root: Path, base: str, head: str, *extra: str) -> tuple[str, str]:
        (root / "generated.json").write_text(oc.dump_index(INDEX), encoding="utf-8")
        summary = root / "summary.md"
        _, out, _ = run(["diff", "--root", str(root), "--base", base, "--head", head, "--generated-index", str(root / "generated.json"), "--summary", str(summary), *extra])
        return out, summary.read_text(encoding="utf-8")

    def test_the_installing_pull_request_is_announced_on_the_output_and_the_summary(self) -> None:
        # #79/AC-6
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            base, head = self.repository(root, None)
            out, summary = self.diff_with_summary(root, base, head, "--surfaces-from-base")
        self.assertIn("instalação do contrato", out)
        self.assertIn("instalação do contrato", summary)

    def test_a_base_with_surfaces_is_judged_without_the_installation_notice(self) -> None:
        # #79/AC-6
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            base, head = self.repository(root, SURFACES)
            out, summary = self.diff_with_summary(root, base, head, "--surfaces-from-base")
        self.assertNotIn("instalação do contrato", out)
        self.assertNotIn("instalação do contrato", summary)

    def test_a_push_without_surfaces_from_base_carries_no_installation_notice(self) -> None:
        # #79/AC-6
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            base, head = self.repository(root, None)
            out, summary = self.diff_with_summary(root, base, head)
        self.assertNotIn("instalação do contrato", out)
        self.assertNotIn("instalação do contrato", summary)

    def test_the_workflow_reads_the_surfaces_from_the_base_on_a_pull_request(self) -> None:
        self.assertIn("--surfaces-from-base", WORKFLOW)
        self.assertRegex(WORKFLOW, r"EVENT_NAME: \$\{\{ github\.event_name \}\}")
        self.assertIn("surfaces-from-base", DOC)


class Lag(unittest.TestCase):
    TAGS = ["0.1.0", "0.3.0", "0.4.0", "0.5.0", "0.6.1", "latest", "sha-abc", "v0.2.0", "1.0.0-rc1"]

    def test_the_latest_is_the_highest_semver_and_non_semver_tags_are_ignored(self) -> None:
        self.assertEqual(oc.latest_version(self.TAGS), (0, 6, 1))
        self.assertIsNone(oc.latest_version(["latest", "main"]))

    def test_a_pin_within_max_lag_passes(self) -> None:
        # #79/AC-4
        self.assertIsNone(oc.lag_problem("0.5.0", self.TAGS, 1))
        self.assertIsNone(oc.lag_problem("0.6.0", self.TAGS, 0))

    def test_a_pin_more_than_max_lag_minor_behind_fails(self) -> None:
        # #79/AC-4
        problem = oc.lag_problem("0.4.0", self.TAGS, 1)
        assert problem is not None
        self.assertIn("0.4.0", problem)
        self.assertIn("0.6.1", problem)
        self.assertIn("max_lag", problem)

    def test_a_pin_on_another_major_fails_even_inside_max_lag(self) -> None:
        # #79/AC-4
        problem = oc.lag_problem("1.9.0", [*self.TAGS], 5)
        assert problem is not None
        self.assertIn("major", problem)

    def test_an_empty_tag_list_is_an_error_not_a_pass(self) -> None:
        # #79/AC-4
        with self.assertRaises(oc.InputError):
            oc.lag_problem("0.4.0", ["latest"], 1)

    def test_the_lag_subcommand_reads_the_version_file_and_the_injected_tags(self) -> None:
        # #79/AC-4
        files = {"version.yml": f"image: {IMAGE}\nmax_lag: 1\n", "tags.json": json.dumps(self.TAGS)}
        with tree(files) as root:
            argv = ["lag", "--version-file", str(root / "version.yml"), "--tags-file", str(root / "tags.json"), "--summary", str(root / "s.md")]
            code, out, _ = run(argv)
            summary = (root / "s.md").read_text(encoding="utf-8")
            (root / "version.yml").write_text(f"image: {IMAGE.replace('0.4.0', '0.5.0')}\nmax_lag: 1\n", encoding="utf-8")
            ok_code, _, _ = run(argv)
        self.assertEqual(code, 1)
        self.assertIn("0.6.1", out)
        self.assertIn("0.6.1", summary)
        self.assertEqual(ok_code, 0)


class FakeResponse:
    def __init__(self, body: Json, link: str = "") -> None:
        self.body = json.dumps(body).encode()
        self.headers = {"Link": link} if link else {}

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


class Registry(unittest.TestCase):
    def test_the_tags_come_from_ghcr_with_a_bearer_token_exchanged_from_the_job_token(self) -> None:
        # #79/AC-4
        seen: list[tuple[str, dict[str, str]]] = []

        # reason: a fake of urllib's opener, called with a Request (#80)
        def opener(request: Any) -> FakeResponse:
            seen.append((request.full_url, dict(request.header_items())))
            if "/token" in request.full_url:
                return FakeResponse({"token": "bearer-xyz"})
            return FakeResponse({"tags": ["0.4.0", "0.5.0"]})

        tags = oc.fetch_tags(oc.parse_image(IMAGE), "job-token", "octocat", opener)
        self.assertEqual(tags, ["0.4.0", "0.5.0"])
        self.assertTrue(seen[0][0].startswith("https://ghcr.io/token?"))
        self.assertIn("repository:barte-ai-services/platform-ontology:pull", seen[0][0])
        self.assertTrue(seen[1][0].startswith("https://ghcr.io/v2/barte-ai-services/platform-ontology/tags/list"))
        self.assertEqual(seen[1][1]["Authorization"], "Bearer bearer-xyz")

    def test_the_job_token_is_never_in_an_url(self) -> None:
        urls: list[str] = []

        # reason: a fake of urllib's opener, called with a Request (#80)
        def opener(request: Any) -> FakeResponse:
            urls.append(request.full_url)
            return FakeResponse({"token": "t", "tags": []})

        oc.fetch_tags(oc.parse_image(IMAGE), "job-token", "octocat", opener)
        self.assertFalse([url for url in urls if "job-token" in url])

    def test_a_registry_other_than_ghcr_never_gets_the_token(self) -> None:
        with self.assertRaises(oc.InputError):
            oc.parse_image(f"evil.example/barte-ai-services/platform-ontology:0.4.0@sha256:{DIGEST}")

    def test_the_authorization_header_is_never_copied_to_a_redirect_target(self) -> None:
        # #79/AC-4: urllib copies `headers` to a redirect on any host; `unredirected_hdrs` it does not
        requests: list[Any] = []

        # reason: a fake of urllib's opener, called with a Request (#80)
        def opener(request: Any) -> FakeResponse:
            requests.append(request)
            return FakeResponse({"token": "bearer-xyz", "tags": []})

        oc.fetch_tags(oc.parse_image(IMAGE), "job-token", "octocat", opener)
        self.assertEqual(len(requests), 2)
        for request in requests:
            with self.subTest(url=request.full_url):
                self.assertIn("Authorization", request.unredirected_hdrs)
                self.assertNotIn("Authorization", request.headers)

    def test_an_image_of_another_repository_of_ghcr_never_gets_the_token(self) -> None:
        # #79/AC-4: the repository is pinned, so a PR cannot point the token at another image
        for repository in ("evil-org/platform-ontology", "barte-ai-services/other-image"):
            with self.subTest(repository=repository):
                with self.assertRaises(oc.InputError):
                    oc.parse_image(f"ghcr.io/{repository}:0.4.0@sha256:{DIGEST}")

    def test_a_failure_of_the_registry_says_the_status_code_and_not_the_body(self) -> None:
        # reason: a fake of urllib's opener, called with a Request (#80)
        def opener(request: Any) -> FakeResponse:
            raise urllib.error.HTTPError(request.full_url, 403, "secret-reason", None, io.BytesIO(b"secret-body"))  # type: ignore[arg-type]

        with self.assertRaises(oc.InputError) as caught:
            oc.fetch_tags(oc.parse_image(IMAGE), "job-token", "octocat", opener)
        self.assertIn("403", caught.exception.annotation())
        self.assertNotIn("secret", caught.exception.annotation())

    def test_a_network_failure_of_the_registry_says_the_exception_class(self) -> None:
        # reason: a fake of urllib's opener, called with a Request (#80)
        def opener(request: Any) -> FakeResponse:
            raise TimeoutError("secret-detail-from-registry")

        with self.assertRaises(oc.InputError) as caught:
            oc.fetch_tags(oc.parse_image(IMAGE), "job-token", "octocat", opener)
        self.assertIn("TimeoutError", caught.exception.annotation())
        self.assertNotIn("secret", caught.exception.annotation())

    def test_a_failure_of_the_registry_does_not_echo_its_text(self) -> None:
        # reason: a fake of urllib's opener, called with a Request (#80)
        def opener(request: Any) -> FakeResponse:
            raise OSError("secret-detail-from-registry")

        with self.assertRaises(oc.InputError) as caught:
            oc.fetch_tags(oc.parse_image(IMAGE), "job-token", "octocat", opener)
        self.assertNotIn("secret-detail", caught.exception.annotation())
        self.assertNotIn("job-token", caught.exception.annotation())

    def test_the_lag_subcommand_without_a_token_in_the_environment_is_an_error(self) -> None:
        with tree({"version.yml": f"image: {IMAGE}\n"}) as root:
            code, _, err = run(["lag", "--version-file", str(root / "version.yml")])
        self.assertEqual(code, 2)
        self.assertIn("REGISTRY_TOKEN", err)


MANIFEST_DIGEST = "sha256:" + "b" * 64
CONFIG_DIGEST = "sha256:" + "c" * 64


class DatesFake:
    """How long ago a tag came out, as the registry would say it; it records which tags were asked for."""

    def __init__(self, hours: dict[str, float]) -> None:
        self.hours = hours
        self.asked: list[str] = []

    def __call__(self, tag: str) -> timedelta:
        self.asked.append(tag)
        return timedelta(hours=self.hours[tag])


class LagByTime(unittest.TestCase):
    """#139: the lag is the time since the oldest release the pin has not adopted, not a count of versions."""

    TAGS = ["0.4.0", "0.5.0", "0.6.0", "0.6.1", "latest", "sha-abc"]

    def test_a_pin_behind_several_releases_all_inside_the_window_passes(self) -> None:
        """#139/AC-1: a burst of releases inside the window does not turn the main red."""
        dates = DatesFake({"0.5.0": 3, "0.6.0": 2, "0.6.1": 1})
        self.assertIsNone(oc.time_lag_problem("0.4.0", self.TAGS, 24, dates))
        self.assertEqual(dates.asked, ["0.5.0"])

    def test_a_pin_behind_a_release_published_before_the_window_is_refused_with_the_full_message(self) -> None:
        """#139/AC-1: the oldest missing release decides, however recent the newer ones are."""
        dates = DatesFake({"0.5.0": 30.25, "0.6.0": 2, "0.6.1": 1})
        problem = oc.time_lag_problem("0.4.0", self.TAGS, 24, dates)
        assert problem is not None
        for piece in ("0.4.0", "0.5.0", "30 h 15 min", "24 h", "max_lag_hours", ".ontology/version.yml"):
            self.assertIn(piece, problem)

    def test_a_release_published_exactly_at_the_window_is_still_accepted(self) -> None:
        """#139/AC-1: only more than the window is refused."""
        self.assertIsNone(oc.time_lag_problem("0.4.0", self.TAGS, 24, DatesFake({"0.5.0": 24})))

    def test_a_pin_on_another_major_is_refused_inside_the_window_and_without_a_date(self) -> None:
        """#139/AC-1: a different major is refused as before, and costs no registry call."""
        dates = DatesFake({})
        problem = oc.time_lag_problem("1.9.0", [*self.TAGS], 24, dates)
        assert problem is not None
        self.assertIn("major", problem)
        self.assertEqual(dates.asked, [])

    def test_a_pin_already_at_the_latest_passes_without_a_date(self) -> None:
        """#139/AC-1: nothing newer, nothing to date."""
        dates = DatesFake({})
        self.assertIsNone(oc.time_lag_problem("0.6.1", self.TAGS, 0, dates))
        self.assertEqual(dates.asked, [])

    def test_a_window_of_zero_refuses_any_release_the_pin_has_not_adopted(self) -> None:
        """#139/AC-1"""
        self.assertIsNotNone(oc.time_lag_problem("0.6.0", self.TAGS, 0, DatesFake({"0.6.1": 0.5})))

    def test_an_age_is_written_in_hours_and_minutes(self) -> None:
        """#139/AC-1"""
        self.assertEqual(oc.format_age(timedelta(hours=30, minutes=15)), "30 h 15 min")
        self.assertEqual(oc.format_age(timedelta(hours=2)), "2 h")
        self.assertEqual(oc.format_age(timedelta(minutes=45)), "45 min")

    def test_the_window_comes_from_max_lag_hours_and_defaults_to_24(self) -> None:
        """#139/AC-1"""
        self.assertEqual(oc.read_version(f"image: {IMAGE}\nmax_lag_hours: 6\n").max_lag_hours, 6)
        self.assertEqual(oc.read_version(f"image: {IMAGE}\n").max_lag_hours, 24)

    def test_a_version_file_with_only_max_lag_keeps_counting_versions(self) -> None:
        """#139/AC-2"""
        pin = oc.read_version(f"image: {IMAGE}\nmax_lag: 1\n")
        self.assertEqual((pin.max_lag, pin.max_lag_hours), (1, None))

    def test_the_time_window_wins_when_both_keys_are_present(self) -> None:
        """#139/AC-2: the precedence is the time window."""
        pin = oc.read_version(f"image: {IMAGE}\nmax_lag: 5\nmax_lag_hours: 12\n")
        self.assertEqual(pin.max_lag_hours, 12)

    def test_a_window_that_is_not_a_whole_number_of_hours_is_a_bad_input(self) -> None:
        """#139/AC-1"""
        for value in ("-1", "1.5", "true", "soon"):
            with self.subTest(value=value), self.assertRaises(oc.InputError):
                oc.read_version(f"image: {IMAGE}\nmax_lag_hours: {value}\n")

    def run_lag(self, version: str, hours: dict[str, float] | None = None) -> tuple[int, str, str]:
        files = {"version.yml": version, "tags.json": json.dumps(self.TAGS)}
        if hours is not None:
            files["dates.json"] = json.dumps({tag: (datetime.now(timezone.utc) - timedelta(hours=age)).isoformat() for tag, age in hours.items()})
        with tree(files) as root:
            argv = ["lag", "--version-file", str(root / "version.yml"), "--tags-file", str(root / "tags.json")]
            if hours is not None:
                argv += ["--dates-file", str(root / "dates.json")]
            return run(argv)

    def test_the_subcommand_refuses_a_pin_behind_a_release_older_than_the_window(self) -> None:
        """#139/AC-1: the dates are injected, the real clock decides the age."""
        stale: dict[str, float] = {"0.5.0": 48}
        code, out, _ = self.run_lag(f"image: {IMAGE}\nmax_lag_hours: 24\n", stale)
        self.assertEqual(code, 1)
        self.assertIn("0.5.0", out)
        self.assertIn("48 h", out)

    def test_the_subcommand_passes_a_pin_behind_releases_inside_the_window(self) -> None:
        """#139/AC-1"""
        code, _, _ = self.run_lag(f"image: {IMAGE}\n", {"0.5.0": 2, "0.6.0": 1})
        self.assertEqual(code, 0)

    def test_the_subcommand_with_the_window_wins_over_a_generous_max_lag(self) -> None:
        """#139/AC-2: max_lag 5 would pass, the 24 h window refuses."""
        code, _, _ = self.run_lag(f"image: {IMAGE}\nmax_lag: 5\nmax_lag_hours: 24\n", {"0.5.0": 48})
        self.assertEqual(code, 1)

    def test_a_version_file_with_only_max_lag_needs_no_date_and_behaves_as_before(self) -> None:
        """#139/AC-2: no dates file, no registry, the count of versions decides."""
        code, out, _ = self.run_lag(f"image: {IMAGE}\nmax_lag: 1\n")
        self.assertEqual(code, 1)
        self.assertIn("max_lag", out)
        self.assertNotIn("max_lag_hours", out)
        ok, _, _ = self.run_lag(f"image: {IMAGE}\nmax_lag: 2\n")
        self.assertEqual(ok, 0)

    def test_a_missing_date_for_the_oldest_release_is_a_bad_input_not_a_pass(self) -> None:
        """#139/AC-1"""
        code, _, err = self.run_lag(f"image: {IMAGE}\n", {"0.6.0": 1})
        self.assertEqual(code, 2)
        self.assertIn("0.5.0", err)


class ReleaseDate(unittest.TestCase):
    """#139/AC-3: the date is the `created` of the image config in ghcr.io, read with the token the check already has."""

    # reason: the fake opener stands in for urllib's `urlopen`, and the requests are urllib Requests (#139)
    def opener(self, manifest: Json, created: object = "2026-12-09T10:00:00Z") -> tuple[Any, list[Any]]:
        # reason: urllib Requests, recorded for the assertions (#139)
        requests: list[Any] = []

        # reason: a fake of urllib's opener, called with a Request (#139)
        def opener(request: Any) -> FakeResponse:
            requests.append(request)
            url = request.full_url
            if "/token" in url:
                return FakeResponse({"token": "bearer-xyz"})
            if "/blobs/" in url:
                return FakeResponse({"created": created})
            if url.endswith(f"/manifests/{MANIFEST_DIGEST}"):
                return FakeResponse({"config": {"digest": CONFIG_DIGEST}})
            return FakeResponse(manifest)

        return opener, requests

    # reason: the opener is the fake of `opener` above (#139)
    def fetch(self, opener: Any, tag: str = "0.5.0") -> datetime:
        ref = oc.parse_image(IMAGE)
        return oc.fetch_created(ref, tag, oc.registry_bearer(ref, "job-token", "octocat", opener), opener)

    def test_the_date_is_the_created_of_the_config_blob_of_the_tag_manifest(self) -> None:
        """#139/AC-3"""
        opener, requests = self.opener({"config": {"digest": CONFIG_DIGEST}})
        self.assertEqual(self.fetch(opener), datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc))
        urls = [request.full_url for request in requests]
        self.assertTrue(urls[1].endswith("/v2/barte-ai-services/platform-ontology/manifests/0.5.0"))
        self.assertTrue(urls[2].endswith(f"/v2/barte-ai-services/platform-ontology/blobs/{CONFIG_DIGEST}"))

    def test_an_index_manifest_is_followed_one_step_to_its_first_manifest(self) -> None:
        """#139/AC-3"""
        opener, requests = self.opener({"manifests": [{"digest": MANIFEST_DIGEST}]})
        self.fetch(opener)
        self.assertTrue(requests[2].full_url.endswith(f"/manifests/{MANIFEST_DIGEST}"))

    def test_the_token_is_never_in_an_url_and_never_follows_a_redirect(self) -> None:
        """#139/AC-3: no new secret, no token in an argument or a URL, and no copy of the header to another host."""
        opener, requests = self.opener({"config": {"digest": CONFIG_DIGEST}})
        self.fetch(opener)
        for request in requests:
            with self.subTest(url=request.full_url):
                self.assertNotIn("job-token", request.full_url)
                self.assertIn("Authorization", request.unredirected_hdrs)
                self.assertNotIn("Authorization", request.headers)

    def test_a_nanosecond_timestamp_from_the_builder_is_read(self) -> None:
        """#139/AC-3"""
        opener, _ = self.opener({"config": {"digest": CONFIG_DIGEST}}, "2026-12-09T10:00:00.123456789Z")
        self.assertEqual(self.fetch(opener).hour, 10)

    def test_a_config_without_a_valid_created_is_a_bad_input(self) -> None:
        """#139/AC-3"""
        for created in (None, "yesterday", 5):
            opener, _ = self.opener({"config": {"digest": CONFIG_DIGEST}}, created)
            with self.subTest(created=created), self.assertRaises(oc.InputError):
                self.fetch(opener)

    def test_a_config_digest_that_is_not_a_sha256_never_reaches_a_url(self) -> None:
        """#139/AC-3"""
        opener, requests = self.opener({"config": {"digest": "../../evil"}})
        with self.assertRaises(oc.InputError):
            self.fetch(opener)
        self.assertEqual(len(requests), 2)

    def test_a_registry_failure_says_the_status_and_not_the_body_or_the_token(self) -> None:
        """#139/AC-3"""
        # reason: a fake of urllib's opener, called with a Request (#139)
        def opener(request: Any) -> FakeResponse:
            raise urllib.error.HTTPError(request.full_url, 404, "secret-reason", None, io.BytesIO(b"secret-body"))  # type: ignore[arg-type]

        with self.assertRaises(oc.InputError) as caught:
            oc.fetch_created(oc.parse_image(IMAGE), "0.5.0", "bearer-xyz", opener)
        self.assertIn("404", caught.exception.annotation())
        self.assertNotIn("secret", caught.exception.annotation())
        self.assertNotIn("bearer-xyz", caught.exception.annotation())

    def test_the_workflow_still_gives_the_lag_step_only_the_job_token(self) -> None:
        """#139/AC-3: no secret is added to the reusable workflow."""
        self.assertNotIn("secrets.", WORKFLOW)
        self.assertIn("REGISTRY_TOKEN: ${{ github.token }}", WORKFLOW)


class LagDocs(unittest.TestCase):
    def test_the_doc_says_the_window_replaces_the_count_and_which_key_wins(self) -> None:
        """#139/AC-2"""
        for piece in ("max_lag_hours", "janela", "descontinuado", "vence"):
            self.assertIn(piece, DOC)


class ImageAndOutput(unittest.TestCase):
    def test_the_image_subcommand_prints_the_image_of_the_version_file(self) -> None:
        with tree({"version.yml": f"image: {IMAGE}\nmax_lag: 1\n"}) as root:
            code, out, _ = run(["image", "--version-file", str(root / "version.yml")])
        self.assertEqual((code, out.strip()), (0, IMAGE))

    def test_an_image_without_digest_is_refused(self) -> None:
        with tree({"version.yml": "image: ghcr.io/barte-ai-services/platform-ontology:0.4.0\n"}) as root:
            code, out, err = run(["image", "--version-file", str(root / "version.yml")])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("digest", err)

    def test_a_generated_index_that_is_not_json_is_a_bad_input_not_a_traceback(self) -> None:
        # #79/AC-3
        files = {".ontology/surfaces.yml": SURFACES, "generated.json": "{nope", "change.diff": ""}
        with tree(files) as root:
            code, _, err = run(["diff", "--root", str(root), "--diff", str(root / "change.diff"), "--generated-index", str(root / "generated.json")])
        self.assertEqual(code, 2)
        self.assertIn("JSON", err)

    def test_a_missing_version_file_is_refused(self) -> None:
        code, _, err = run(["image", "--version-file", "/nonexistent/version.yml"])
        self.assertEqual(code, 2)
        self.assertIn("version.yml", err)

    def test_a_refused_value_cannot_start_a_workflow_command(self) -> None:
        error = oc.InputError("bad", "x\n::error::injected")
        self.assertNotIn("\n", error.annotation())

    def test_summary_cells_escape_pipes_and_tags(self) -> None:
        refusal = oc.Refusal("a|b.ts", 1, "s", "<b>", "w\nx", "msg")
        table = oc.summary_table([refusal])
        self.assertNotIn("<b>", table)
        self.assertIn("a\\|b.ts", table)
        self.assertEqual(len([line for line in table.splitlines() if line.startswith("|")]), 3)


class WorkflowContract(unittest.TestCase):
    def test_workflow_exists(self) -> None:
        self.assertTrue(WORKFLOW, "ontology-conformance.yml missing")

    def test_it_is_a_reusable_workflow_with_an_optional_path(self) -> None:
        self.assertRegex(WORKFLOW, r"(?m)^on:\n  workflow_call:")
        self.assertRegex(WORKFLOW, r'(?s)      path:\n.*?default: "\.ontology"')
        self.assertNotRegex(WORKFLOW, r"(?s)      path:\n(?:        [^\n]*\n)*?        required: true")

    def test_every_action_is_pinned_by_a_40_hex_sha_with_its_tag(self) -> None:
        uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S.*)$", WORKFLOW)
        self.assertTrue(uses)
        for line in uses:
            with self.subTest(uses=line):
                self.assertRegex(line, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(\.\d+)*$")
        self.assertIn("actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2", WORKFLOW)

    def test_permissions_are_contents_and_packages_read_and_nothing_else(self) -> None:
        blocks = re.findall(r"(?m)^( *)permissions:\n((?:\1  .+\n)+)", WORKFLOW)
        self.assertGreaterEqual(len(blocks), 2)
        for _, body in blocks:
            self.assertEqual(sorted(line.strip() for line in body.strip().splitlines()), ["contents: read", "packages: read"])
        self.assertNotIn("id-token", WORKFLOW)

    def test_the_registry_token_goes_in_by_env_and_stdin_never_argv(self) -> None:
        self.assertIn("--password-stdin", WORKFLOW)
        self.assertRegex(WORKFLOW, r"REGISTRY_TOKEN: \$\{\{ github\.token \}\}")
        self.assertNotIn("secrets.", WORKFLOW)
        self.assertNotRegex(WORKFLOW, r"docker login[^\n]*(-p |--password )")
        self.assertNotRegex(WORKFLOW, r"--token")

    def test_every_checkout_drops_the_credentials(self) -> None:
        steps = [step for step in re.split(r"(?m)^\s+- ", WORKFLOW) if "actions/checkout@" in step]
        self.assertEqual(len(steps), 2)
        for step in steps:
            with self.subTest(step=step.splitlines()[0]):
                self.assertIn("persist-credentials: false", step)

    def test_the_caller_is_checked_out_with_the_whole_history(self) -> None:
        # #79/AC-1: base..head needs the base commit
        self.assertIn("fetch-depth: 0", WORKFLOW)

    def test_every_job_has_a_timeout(self) -> None:
        jobs_block = WORKFLOW.split("\njobs:\n", 1)[1]
        bodies = re.split(r"(?m)^  [\w-]+:\n", jobs_block)[1:]
        self.assertTrue(bodies)
        for body in bodies:
            self.assertIn("timeout-minutes:", body)

    def test_nothing_untrusted_is_interpolated_inside_a_run(self) -> None:
        for match in re.finditer(r"(?ms)^\s+run:\s*[|>]?-?\s*\n?(.*?)(?=^\s+(?:- |[\w-]+:)|\Z)", WORKFLOW):
            with self.subTest(run=match.group(1)[:40]):
                self.assertNotIn("${{", match.group(1))

    def test_inputs_and_event_values_reach_the_shell_through_env(self) -> None:
        for line in WORKFLOW.splitlines():
            if ("inputs." in line or "github.event" in line or "github.base_ref" in line) and "description" not in line and not line.lstrip().startswith("#"):
                with self.subTest(line=line):
                    self.assertRegex(line, r"^\s+(?:[A-Z_]+|ref): \$\{\{ ")

    def test_it_runs_the_script_of_this_repository_at_the_commit_the_caller_pinned(self) -> None:
        self.assertIn("job.workflow_sha", WORKFLOW)
        self.assertIn("job.workflow_repository", WORKFLOW)
        self.assertIn("path: .ontology-conformance", WORKFLOW)
        self.assertIn(".github/scripts/ontology_conformance.py", WORKFLOW)

    def test_the_image_is_read_and_refused_before_the_login(self) -> None:
        # #79/AC-3: an image without a digest never reaches docker
        self.assertIn('"$script" image', WORKFLOW)
        self.assertLess(WORKFLOW.index('"$script" image'), WORKFLOW.index("docker login", WORKFLOW.index("\njobs:")))

    def test_it_generates_the_index_diffs_and_checks_the_lag(self) -> None:
        for command in ('"$script" index', '"$script" diff', '"$script" lag'):
            with self.subTest(command=command):
                self.assertIn(command, WORKFLOW)
        self.assertIn("--generated-index", WORKFLOW)
        self.assertIn("GITHUB_STEP_SUMMARY", WORKFLOW)
        self.assertRegex(WORKFLOW, r"docker cp \"\$container:")

    def test_the_container_is_removed_even_on_failure(self) -> None:
        self.assertRegex(WORKFLOW, r"trap '[^']*docker rm[^']*' EXIT")

    def test_the_range_is_the_pull_request_base_and_head_or_before_and_after_on_push(self) -> None:
        self.assertIn("pull_request.base.sha", WORKFLOW)
        self.assertIn("pull_request.head.sha", WORKFLOW)
        self.assertIn("github.event.before", WORKFLOW)
        self.assertIn("github.event.after", WORKFLOW)

    def test_the_failures_of_the_steps_are_all_reported_before_the_job_fails(self) -> None:
        self.assertRegex(WORKFLOW, r"status=0")
        self.assertRegex(WORKFLOW, r"exit \"\$status\"")

    def test_header_shows_the_activation_pinned_by_sha(self) -> None:
        self.assertIn("Activation in the calling repository", WORKFLOW)
        self.assertRegex(WORKFLOW, r"barte-ai-services/\.github/\.github/workflows/ontology-conformance\.yml@<sha>")

    def test_scripts_test_runs_this_module_and_watches_its_paths(self) -> None:
        self.assertIn("ontology_conformance_test.py", SCRIPTS_TEST)
        self.assertIn('".github/workflows/ontology-conformance.yml"', SCRIPTS_TEST)
        self.assertIn('"docs/ontology-conformance.md"', SCRIPTS_TEST)


class Docs(unittest.TestCase):
    def test_the_doc_exists_and_describes_the_contract_and_the_activation(self) -> None:
        self.assertTrue(DOC, "docs/ontology-conformance.md missing")
        for piece in ("version.yml", "index.json", "surfaces.yml", "max_lag", "ontology-conformance.yml@<sha>", "x-ontology"):
            with self.subTest(piece=piece):
                self.assertIn(piece, DOC)

    def test_the_doc_has_no_em_or_en_dash(self) -> None:
        self.assertNotIn("—", DOC)
        self.assertNotIn("–", DOC)


if __name__ == "__main__":
    unittest.main()


LEGACY_SUMMARY = "### Atraso da versão fixada\n\nA versão 0.5.0 está dentro do atraso aceito (max_lag 1).\n"


class LagLogOnPass(unittest.TestCase):
    """#145: a passing `lag` under `max_lag_hours` shows what it measured, to stdout and to the job summary."""

    TAGS = ["0.4.0", "0.5.0", "0.6.0", "0.6.1", "latest"]

    # reason: the opener fake is called with a urllib Request and returns a FakeResponse (#145)
    def registry(self, manifest: Json, created: str) -> tuple[Any, list[str]]:
        urls: list[str] = []

        # reason: a fake of urllib's opener, called with a Request (#145)
        def opener(request: Any) -> FakeResponse:
            urls.append(request.full_url)
            if "/token" in request.full_url:
                return FakeResponse({"token": "bearer-xyz"})
            if "/tags/list" in request.full_url:
                return FakeResponse({"tags": self.TAGS})
            if "/blobs/" in request.full_url:
                return FakeResponse({"created": created})
            if request.full_url.endswith(f"/manifests/{MANIFEST_DIGEST}"):
                return FakeResponse({"config": {"digest": CONFIG_DIGEST}})
            return FakeResponse(manifest)

        return opener, urls

    def run_injected(self, version: str, created: dict[str, str] | None = None) -> tuple[int, str, str, str]:
        files = {"version.yml": version, "tags.json": json.dumps(self.TAGS)}
        if created is not None:
            files["dates.json"] = json.dumps(created)
        with tree(files) as root:
            argv = ["lag", "--version-file", str(root / "version.yml"), "--tags-file", str(root / "tags.json"), "--summary", str(root / "s.md")]
            if created is not None:
                argv += ["--dates-file", str(root / "dates.json")]
            code, out, err = run(argv)
            return code, out, err, (root / "s.md").read_text(encoding="utf-8")

    def two_hours_ago(self) -> str:
        return (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_a_pass_under_the_window_logs_the_release_its_created_its_age_and_the_window(self) -> None:
        """#145/AC-1: the same text goes to stdout and to the summary."""
        created = self.two_hours_ago()
        code, out, _, summary = self.run_injected(f"image: {IMAGE}\nmax_lag_hours: 24\n", {"0.5.0": created})
        self.assertEqual(code, 0)
        for text in (out, summary):
            with self.subTest(text=text[:20]):
                self.assertIn("versão fixada: 0.4.0", text)
                self.assertIn("release mais antiga que falta: 0.5.0", text)
                self.assertIn(f"created (ghcr.io, UTC): {created}", text)
                self.assertRegex(text, r"idade: 2 h( \d+ min)?\n")
                self.assertIn("janela: 24 h", text)
        self.assertIn("A versão 0.4.0 está dentro do atraso aceito", summary)

    def test_a_pin_at_the_latest_says_so_and_reads_no_date(self) -> None:
        """#145/AC-2: no dates file is given, so a date read would be an input error."""
        code, out, _, summary = self.run_injected(f"image: {IMAGE.replace('0.4.0', '0.6.1')}\nmax_lag_hours: 24\n")
        self.assertEqual(code, 0)
        for text in (out, summary):
            self.assertIn("já é a última release publicada", text)
            self.assertIn("nenhuma data foi lida", text)
            self.assertNotIn("created", text)

    def test_the_max_lag_only_output_is_byte_identical_to_the_one_before(self) -> None:
        """#145/AC-3: the strings of the count-of-versions path, as they were before this change."""
        _, out, _, summary = self.run_injected(f"image: {IMAGE.replace('0.4.0', '0.5.0')}\nmax_lag: 1\n")
        self.assertEqual(out, "")
        self.assertEqual(summary, LEGACY_SUMMARY)

    def test_a_refusal_keeps_its_output_and_adds_no_passing_log(self) -> None:
        """#145/AC-1: the passing log is for a pass only."""
        code, out, _, summary = self.run_injected(f"image: {IMAGE}\nmax_lag_hours: 24\n", {"0.5.0": "2020-01-01T00:00:00Z"})
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("recusa: "))
        self.assertNotIn("release mais antiga que falta", summary)

    def test_a_run_against_the_registry_logs_no_token_header_or_body(self) -> None:
        """#145/AC-1: the whole path, the registry faked at the opener; nothing the registry or the env gave is printed."""
        opener, _ = self.registry({"config": {"digest": CONFIG_DIGEST}}, self.two_hours_ago())
        with tree({"version.yml": f"image: {IMAGE}\nmax_lag_hours: 24\n"}) as root:
            argv = ["lag", "--version-file", str(root / "version.yml"), "--summary", str(root / "s.md")]
            with mock.patch.dict(os.environ, {"REGISTRY_TOKEN": "job-token"}), mock.patch.object(oc, "registry_opener", opener):
                code, out, err = run(argv)
            summary = (root / "s.md").read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("release mais antiga que falta: 0.5.0", out)
        for secret in ("job-token", "bearer-xyz", "Authorization", "Bearer", "Basic", CONFIG_DIGEST):
            for text in (out, err, summary):
                self.assertNotIn(secret, text)

    def test_a_pin_at_the_latest_makes_no_manifest_request_against_the_registry(self) -> None:
        """#145/AC-2"""
        opener, urls = self.registry({"config": {"digest": CONFIG_DIGEST}}, self.two_hours_ago())
        with tree({"version.yml": f"image: {IMAGE.replace('0.4.0', '0.6.1')}\n"}) as root:
            with mock.patch.dict(os.environ, {"REGISTRY_TOKEN": "job-token"}), mock.patch.object(oc, "registry_opener", opener):
                code, _, _ = run(["lag", "--version-file", str(root / "version.yml")])
        self.assertEqual(code, 0)
        self.assertEqual([url for url in urls if "/manifests/" in url or "/blobs/" in url], [])

    def test_an_empty_image_index_is_a_registry_error_with_exit_2(self) -> None:
        """#145: `manifests[0]` of an empty index was an IndexError that escaped as a traceback."""
        opener, _ = self.registry({"manifests": []}, self.two_hours_ago())
        with self.assertRaises(oc.InputError) as caught:
            oc.fetch_created(oc.parse_image(IMAGE), "0.5.0", "bearer-xyz", opener)
        self.assertIn("IndexError", caught.exception.annotation())
        with tree({"version.yml": f"image: {IMAGE}\n"}) as root:
            with mock.patch.dict(os.environ, {"REGISTRY_TOKEN": "job-token"}), mock.patch.object(oc, "registry_opener", opener):
                code, _, err = run(["lag", "--version-file", str(root / "version.yml")])
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)

    def test_an_age_just_past_the_window_never_prints_as_the_window(self) -> None:
        """#145: 24 h and 30 s used to print "24 h" against a window of 24 h."""
        self.assertEqual(oc.format_age(timedelta(hours=24, seconds=30)), "24 h 1 min")
        self.assertEqual(oc.format_age(timedelta(hours=24)), "24 h")
        problem = oc.time_lag_problem("0.4.0", self.TAGS, 24, DatesFake({"0.5.0": 24 + 30 / 3600}))
        assert problem is not None
        self.assertIn("há 24 h 1 min", problem)
