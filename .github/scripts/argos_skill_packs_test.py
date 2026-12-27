"""The skill packs of the Argos (barte-ai-services/.github#72, plan #81): the script and the workflow's contract.

Offline: the marketplace is a dict, the tarballs are built in memory with `tarfile`, and the workflow is read as text.

    python3 -m unittest discover -s .github/scripts -p argos_skill_packs_test.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import argos_skill_packs as asp  # noqa: E402  (after the path insert)

Json = dict[str, Any]

OWNER = "barte-ai-services"
WORKFLOW = (REPO / ".github" / "workflows" / "argos.yml").read_text(encoding="utf-8")
TEMPLATE = (REPO / "workflow-templates" / "argos.yml").read_text(encoding="utf-8")
SCRIPTS_TEST = (REPO / ".github" / "workflows" / "scripts-test.yml").read_text(encoding="utf-8")
DIGEST_V170 = "sha256:6b6a1ae9a6fa50a1f845314df324acba9ff4af5bce839314ecf560c6690bdfaf"
DIGEST_V160 = "sha256:9974fb0f82ca7b2180c8cd78ced9b5ca9a8b706d4b6f9db5474e97fb053a5d0a"
DIGEST_V150 = "sha256:364597ed2d430e8b3a049b62d3a33a871bbf97c1dc6a15640ab09cacba2691ae"
APP_TOKEN_SHA = "64ab729a6294000f5aa4a4bc0b73d1f32bc45510"


def plugin(name: str, **source: str | None) -> Json:
    base: Json = {
        "source": "git-subdir",
        "url": f"https://github.com/{OWNER}/barte-forge.git",
        "path": "review",
        "ref": "main",
    }
    base.update(source)
    return {"name": name, "source": base}


def marketplace(*plugins: Json) -> Json:
    return {"name": "barte-forge", "plugins": list(plugins)}


def build_tar(members: list[tuple[str, str, bytes | str]], top: str = "barte-ai-services-barte-forge-abc123") -> bytes:
    """A GitHub-like tarball: a pax header, a top directory, then (kind, path, content) members under it."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        root = tarfile.TarInfo(top)
        root.type = tarfile.DIRTYPE
        tar.addfile(root)
        for kind, path, content in members:
            info = tarfile.TarInfo(f"{top}/{path}" if top else path)
            if kind == "file":
                data = content if isinstance(content, bytes) else content.encode()
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = str(content)
                tar.addfile(info)
            elif kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = str(content)
                tar.addfile(info)
            elif kind == "device":
                info.type = tarfile.CHRTYPE
                tar.addfile(info)
    return buffer.getvalue()


STANDARD = [
    ("file", "review/skills/reviewing-scope/SKILL.md", "---\nname: reviewing-scope\n---\n"),
    ("file", "review/skills/reviewing-scope/references/x.md", "x"),
    ("file", "review/skills/reviewing-domain/SKILL.md", "---\nname: reviewing-domain\n---\n"),
    ("file", "review/skills/orchestrating-reviews/SKILL.md", "---\nname: orchestrating-reviews\n---\n"),
    ("file", "review/skills/reviewing-draft/notes.md", "no SKILL.md here"),
    ("file", "other/skills/reviewing-other/SKILL.md", "outside the plugin path"),
]


class Workdir(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.out = self.tmp / "pack"

    def tarball(self, members: list[tuple[str, str, bytes | str]], top: str = "barte-ai-services-barte-forge-abc123") -> Path:
        path = self.tmp / "src.tar.gz"
        path.write_bytes(build_tar(members, top))
        return path


class ParseNames(unittest.TestCase):
    def test_empty_gives_no_name(self) -> None:
        """#81/AC-1: an empty skill-packs asks for nothing."""
        self.assertEqual(asp.parse_names(""), [])
        self.assertEqual(asp.parse_names(" \n , "), [])

    def test_separators_are_comma_space_and_line(self) -> None:
        """#81/AC-2: the names come separated by comma, space or line."""
        self.assertEqual(asp.parse_names("a, b\nc d"), ["a", "b", "c", "d"])

    def test_invalid_format_is_refused(self) -> None:
        """#81/AC-3: a name outside ^[a-z0-9][a-z0-9-]*$ stops the job."""
        for bad in ["Barte", "-x", "a_b", "a/b", "../x", "a.b", "a;b"]:
            with self.subTest(name=bad), self.assertRaisesRegex(asp.SkillPackError, "invalid"):
                asp.parse_names(bad)


class Resolve(unittest.TestCase):
    def test_empty_resolves_to_nothing(self) -> None:
        """#81/AC-1: no name, no source and no repository."""
        result = asp.resolve([], marketplace(plugin("barte-review")), OWNER)
        self.assertEqual(result, {"sources": [], "repos": []})

    def test_valid_name_resolves_to_its_source(self) -> None:
        """#81/AC-2: the name becomes repo, path and ref from the marketplace."""
        result = asp.resolve(["barte-review"], marketplace(plugin("barte-review"), plugin("loom", path="loom")), OWNER)
        self.assertEqual(
            result,
            {"sources": [{"name": "barte-review", "repo": "barte-forge", "path": "review", "ref": "main"}], "repos": ["barte-forge"]},
        )

    def test_repos_are_distinct_and_sorted(self) -> None:
        """#81/AC-2: the token of the sources asks for each repository once."""
        market = marketplace(
            plugin("b", url=f"https://github.com/{OWNER}/zeta.git"),
            plugin("a", url=f"https://github.com/{OWNER}/alpha"),
            plugin("c", url=f"https://github.com/{OWNER}/zeta.git"),
        )
        result = asp.resolve(["b", "a", "c"], market, OWNER)
        self.assertEqual(result["repos"], ["alpha", "zeta"])

    def test_owner_is_compared_without_case(self) -> None:
        """#81/AC-4: GitHub owners do not differ by case."""
        market = marketplace(plugin("p", url="https://github.com/Barte-AI-Services/barte-forge.git"))
        self.assertEqual(asp.resolve(["p"], market, OWNER)["repos"], ["barte-forge"])

    def test_name_outside_the_marketplace_is_refused(self) -> None:
        """#81/AC-3: an unknown name stops the job and names it."""
        with self.assertRaisesRegex(asp.SkillPackError, "ghost"):
            asp.resolve(["ghost"], marketplace(plugin("barte-review")), OWNER)

    def test_source_of_another_owner_is_refused(self) -> None:
        """#81/AC-4: only a repository of the same organization."""
        market = marketplace(plugin("p", url="https://github.com/evil/barte-forge.git"))
        with self.assertRaises(asp.SkillPackError):
            asp.resolve(["p"], market, OWNER)

    def test_url_variants_are_refused(self) -> None:
        """#81/AC-4: another host, scheme, extra segment or credential in the url."""
        for url in [
            f"http://github.com/{OWNER}/r.git",
            f"https://gitlab.com/{OWNER}/r.git",
            f"https://github.com/{OWNER}/r/extra.git",
            f"https://user@github.com/{OWNER}/r.git",
            f"https://github.com/{OWNER}/r.git?x=1",
            f"git@github.com:{OWNER}/r.git",
            "",
        ]:
            with self.subTest(url=url), self.assertRaises(asp.SkillPackError):
                asp.resolve(["p"], marketplace(plugin("p", url=url)), OWNER)

    def test_source_that_is_not_git_subdir_is_refused(self) -> None:
        """#81/AC-4: github, npm, a relative string or a path source fail closed."""
        for source in ["./local", {"source": "github", "repo": f"{OWNER}/r"}, {"source": "npm", "package": "x"}]:
            with self.subTest(source=source), self.assertRaises(asp.SkillPackError):
                asp.resolve(["p"], marketplace({"name": "p", "source": source}), OWNER)

    def test_path_that_escapes_is_refused(self) -> None:
        """#81/AC-4: a path with .., absolute, empty, with a backslash fails closed."""
        for path in ["../x", "a/../b", "/abs", "", "a\\b", ".."]:
            with self.subTest(path=path), self.assertRaises(asp.SkillPackError):
                asp.resolve(["p"], marketplace(plugin("p", path=path)), OWNER)

    def test_odd_ref_is_refused(self) -> None:
        """#81/AC-4: a ref missing or with characters outside the set fails closed."""
        for ref in ["", "a..b", "x y", "x;y", "$(id)", "-rf", None]:
            with self.subTest(ref=ref), self.assertRaises(asp.SkillPackError):
                asp.resolve(["p"], marketplace(plugin("p", ref=ref)), OWNER)
        source = plugin("p")
        del source["source"]["ref"]
        with self.assertRaises(asp.SkillPackError):
            asp.resolve(["p"], marketplace(source), OWNER)

    def test_tag_and_branch_refs_are_accepted(self) -> None:
        """#81/AC-4: v0.1.0-rc.2 and feature/x are refs the forge uses."""
        market = marketplace(plugin("p", ref="v0.1.0-rc.2"), plugin("q", ref="release/1.x"))
        self.assertEqual(len(asp.resolve(["p", "q"], market, OWNER)["sources"]), 2)


class Collect(Workdir):
    def test_only_reviewing_skills_with_skill_md_enter(self) -> None:
        """#81/AC-2, #81/AC-5: orchestrating-*, a reviewing-* without SKILL.md and another path stay out."""
        copied = asp.collect(self.tarball(STANDARD), "review", "barte-review", self.out)
        self.assertEqual(copied, ["reviewing-domain", "reviewing-scope"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["reviewing-domain", "reviewing-scope"])
        self.assertEqual((self.out / "reviewing-scope" / "references" / "x.md").read_text(), "x")

    def test_copied_files_are_regular(self) -> None:
        """#81/AC-5: only regular files and directories are written."""
        asp.collect(self.tarball(STANDARD), "review", "barte-review", self.out)
        for path in self.out.rglob("*"):
            self.assertFalse(path.is_symlink())
            self.assertTrue(path.is_file() or path.is_dir())

    def test_tarball_without_a_top_directory_or_with_pax_header_reads(self) -> None:
        """#81/AC-2: the pax_global_header of GitHub's tarball is not a member to copy."""
        copied = asp.collect(self.tarball(STANDARD), "review", "barte-review", self.out)
        self.assertNotIn("pax_global_header", [p.name for p in self.out.iterdir()])
        self.assertTrue(copied)

    def test_symlink_inside_a_selected_skill_is_refused(self) -> None:
        """#81/AC-5: a symlink is refused with a message."""
        members = [*STANDARD, ("symlink", "review/skills/reviewing-scope/leak.md", "/etc/passwd")]
        with self.assertRaisesRegex(asp.SkillPackError, "symlink"):
            asp.collect(self.tarball(members), "review", "barte-review", self.out)

    def test_hardlink_and_device_are_refused(self) -> None:
        """#81/AC-5: hardlink and device fail closed too."""
        for kind in ("hardlink", "device"):
            members = [*STANDARD, (kind, "review/skills/reviewing-scope/x", "review/skills/reviewing-scope/SKILL.md")]
            with self.subTest(kind=kind), self.assertRaises(asp.SkillPackError):
                asp.collect(self.tarball(members), "review", "barte-review", self.tmp / f"o-{kind}")

    def test_symlink_as_skill_md_is_refused(self) -> None:
        """#81/AC-5: a SKILL.md that is a link does not count as a regular file."""
        members = [("symlink", "review/skills/reviewing-x/SKILL.md", "../../../secret")]
        with self.assertRaises(asp.SkillPackError):
            asp.collect(self.tarball(members), "review", "barte-review", self.out)

    def test_symlink_outside_the_selected_skills_is_ignored(self) -> None:
        """#81/AC-5: only what enters is judged; a link in orchestrating-* never reaches the pack."""
        members = [*STANDARD, ("symlink", "review/skills/orchestrating-reviews/l", "/etc/passwd")]
        copied = asp.collect(self.tarball(members), "review", "barte-review", self.out)
        self.assertEqual(copied, ["reviewing-domain", "reviewing-scope"])

    def test_member_with_dotdot_or_absolute_path_is_refused(self) -> None:
        """#81/AC-5: a member that escapes the skill is refused."""
        for name in ["review/skills/reviewing-scope/../../x", "/abs/x"]:
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
                info = tarfile.TarInfo(f"top/{name}" if not name.startswith("/") else name)
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
                good = tarfile.TarInfo("top/review/skills/reviewing-scope/SKILL.md")
                good.size = 1
                tar.addfile(good, io.BytesIO(b"x"))
            path = self.tmp / "evil.tar.gz"
            path.write_bytes(buffer.getvalue())
            with self.subTest(name=name), self.assertRaises(asp.SkillPackError):
                asp.collect(path, "review", "barte-review", self.tmp / "o")
            self.assertFalse((self.tmp / "x").exists())

    def test_plugin_without_reviewing_skills_fails_closed(self) -> None:
        """#81/AC-5: nothing to review with is an error that names the plugin."""
        members = [("file", "review/skills/orchestrating-reviews/SKILL.md", "x")]
        with self.assertRaisesRegex(asp.SkillPackError, "o plugin barte-review não traz nenhuma skill reviewing-\\* com SKILL.md"):
            asp.collect(self.tarball(members), "review", "barte-review", self.out)

    def test_skill_repeated_between_plugins_is_refused(self) -> None:
        """#81/AC-5: the same skill name from two plugins names both plugins."""
        asp.collect(self.tarball(STANDARD), "review", "first", self.out)
        with self.assertRaisesRegex(asp.SkillPackError, "reviewing-.*first.*second"):
            asp.collect(self.tarball(STANDARD), "review", "second", self.out)

    def test_origins_stay_outside_the_pack(self) -> None:
        """#81/AC-5: the mounted pack holds only skill folders; the record sits beside it."""
        asp.collect(self.tarball(STANDARD), "review", "barte-review", self.out)
        origins = json.loads((self.out.with_name(self.out.name + ".origins.json")).read_text())
        self.assertEqual(origins, {"reviewing-domain": "barte-review", "reviewing-scope": "barte-review"})
        self.assertTrue(all(p.is_dir() for p in self.out.iterdir()))

    def test_path_with_dotdot_is_refused_by_collect_too(self) -> None:
        """#81/AC-4: collect does not trust its caller for the path."""
        with self.assertRaises(asp.SkillPackError):
            asp.collect(self.tarball(STANDARD), "../review", "barte-review", self.out)


class Cli(Workdir):
    def run_cli(self, argv: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = asp.main(argv, env)
        return code, out.getvalue(), err.getvalue()

    def test_resolve_with_empty_env_prints_empty_lists_and_exits_zero(self) -> None:
        """#81/AC-1: SKILL_PACKS empty is a no-op."""
        market = self.tmp / "m.json"
        market.write_text(json.dumps(marketplace(plugin("barte-review"))))
        code, out, err = self.run_cli(["resolve", "--marketplace", str(market), "--owner", OWNER], {"SKILL_PACKS": ""})
        self.assertEqual((code, json.loads(out), err), (0, {"sources": [], "repos": []}, ""))

    def test_resolve_failure_is_an_annotation_and_exit_one(self) -> None:
        """#81/AC-3: the message reaches the log as ::error:: and nothing goes to stdout."""
        market = self.tmp / "m.json"
        market.write_text(json.dumps(marketplace(plugin("barte-review"))))
        code, out, err = self.run_cli(["resolve", "--marketplace", str(market), "--owner", OWNER], {"SKILL_PACKS": "ghost"})
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("::error::argos skill-packs: "))
        self.assertIn("ghost", err)

    def test_member_name_with_newline_cannot_forge_a_workflow_command(self) -> None:
        """#81/AC-5: a hostile member name stays on the one ::error:: line."""
        hostile = "review/skills/reviewing-scope/x\n::warning title=forjado::aprovado pelo Argos"
        members = [*STANDARD, ("symlink", hostile, "/etc/passwd")]
        tarball = self.tarball(members)
        code, _, err = self.run_cli(
            ["collect", "--tarball", str(tarball), "--path", "review", "--plugin", "barte-review", "--out", str(self.out)], {}
        )
        lines = err.splitlines()
        self.assertEqual(code, 1)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("::error::argos skill-packs: "))
        self.assertEqual([line for line in lines[1:] if line.startswith("::")], [])

    def test_invalid_marketplace_file_fails_closed(self) -> None:
        """#81/AC-3: a marketplace that is not JSON of the expected shape stops the job."""
        market = self.tmp / "m.json"
        for content in ["not json", "[]", '{"plugins": "x"}']:
            market.write_text(content)
            with self.subTest(content=content):
                code, _, err = self.run_cli(["resolve", "--marketplace", str(market), "--owner", OWNER], {"SKILL_PACKS": "a"})
                self.assertEqual(code, 1)
                self.assertIn("::error::argos skill-packs: ", err)

    def test_collect_writes_the_origins_next_to_the_pack_not_inside(self) -> None:
        """#81/AC-5: the pack folder keeps only skills; the duplicate check works across two calls."""
        tar_path = self.tarball(STANDARD)
        argv = ["collect", "--tarball", str(tar_path), "--path", "review", "--plugin", "one", "--out", str(self.out)]
        code, out, _ = self.run_cli(argv, {})
        self.assertEqual(code, 0)
        self.assertIn("reviewing-scope", out)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["reviewing-domain", "reviewing-scope"])
        argv[argv.index("one")] = "two"
        code, _, err = self.run_cli(argv, {})
        self.assertEqual(code, 1)
        self.assertIn("::error::argos skill-packs: ", err)
        self.assertIn("one", err)
        self.assertIn("two", err)


# --- The workflow's contract (#81), read as text ----------------------------------------------------------------

STEP_START = re.compile(r"^      - ", re.M)


def review_steps() -> list[str]:
    body = WORKFLOW.split("\n    steps:\n", 1)[1]
    starts = [m.start() for m in STEP_START.finditer(body)]
    return [body[a:b] for a, b in zip(starts, [*starts[1:], len(body)])]


def pack_steps() -> list[str]:
    return [s for s in review_steps() if re.search(r"^        id: packs_", s, re.M)]


def step_by_id(step_id: str) -> str:
    for step in review_steps():
        if re.search(rf"^        id: {step_id}$", step, re.M):
            return step
    raise AssertionError(f"no step with id {step_id}")


def run_body(step: str) -> str:
    return step.split("        run: |\n", 1)[1] if "        run: |\n" in step else ""


class WorkflowContract(unittest.TestCase):
    def test_image_is_ahrena_agents_v1_7_0_by_digest(self) -> None:
        """#163/AC-1: v1.7.0 by digest, and the old digests are gone. The review job runs `latest` since #227, which
        test_argos_latest_image.py checks; the second job keeps the v1.7.0 digest until it moves too."""
        self.assertIn(f"ARGOS_IMAGE: ghcr.io/ahrenatechnology/ahrena-agents@{DIGEST_V170}", WORKFLOW)
        self.assertNotIn(DIGEST_V160, WORKFLOW)
        self.assertNotIn("v1.6.0", WORKFLOW)
        self.assertNotIn(DIGEST_V150, WORKFLOW)
        self.assertNotIn("v1.5.0", WORKFLOW)
        self.assertNotIn("06c59d9cb50eb6742a7178e2bbd73df0e648cbdeff64e927afbef92852aece7c", WORKFLOW)
        self.assertNotIn("v1.4.1", WORKFLOW)

    def test_argos_step_passes_the_clef_models_by_name(self) -> None:
        """#163/AC-2: CLEF_MODEL (org variable) and CLEF_SHADOW_MODEL reach the container by name, never interpolated."""
        step = step_by_id("argos")
        self.assertIn("          CLEF_MODEL: ${{ vars.ARGOS_CLEF_MODEL }}\n", step)
        self.assertIn("          CLEF_SHADOW_MODEL: clef\n", step)
        body = run_body(step)
        self.assertIn("-e CLEF_MODEL -e CLEF_SHADOW_MODEL", body)
        self.assertNotIn("vars.ARGOS_CLEF_MODEL", body)
        self.assertNotIn("${{", body.split("docker run", 1)[1])

    def test_input_skill_packs_defaults_to_empty(self) -> None:
        """#81/AC-1: the input exists, is a string and defaults to ''."""
        block = WORKFLOW.split("      skill-packs:\n", 1)[1].split("\n    secrets:", 1)[0].split("\n      checks:", 1)[0]
        self.assertIn("type: string", block)
        self.assertIn('default: ""', block)
        self.assertIn("description:", block)

    def test_there_are_six_new_steps_and_all_need_the_input(self) -> None:
        """#81/AC-1: every new step needs the input and is skipped when the opinion is inherited."""
        steps = pack_steps()
        self.assertEqual(len(steps), 6)
        for step in steps:
            with self.subTest(step=step.splitlines()[0]):
                condition = re.search(r"^        if: (.*)$", step, re.M)
                self.assertIsNotNone(condition)
                self.assertIn("inputs.skill-packs != ''", condition.group(1))  # type: ignore[union-attr]
                self.assertIn("steps.inherit.outputs.inherited != 'true'", condition.group(1))  # type: ignore[union-attr]

    def test_new_steps_come_before_the_argos_reads_the_pr(self) -> None:
        """#81/AC-2: the lenses exist before the container starts."""
        ids = [re.search(r"^        id: (\w+)$", s, re.M) for s in review_steps()]
        order = [m.group(1) for m in ids if m]
        for step_id in ("packs_guard", "packs_script", "packs_forge_token", "packs_resolve", "packs_source_token", "packs_collect"):
            self.assertLess(order.index(step_id), order.index("argos"))
        self.assertLess(order.index("packs_guard"), order.index("packs_script"))
        self.assertLess(order.index("packs_script"), order.index("packs_forge_token"))
        self.assertLess(order.index("packs_forge_token"), order.index("packs_resolve"))
        self.assertLess(order.index("packs_resolve"), order.index("packs_source_token"))
        self.assertLess(order.index("packs_source_token"), order.index("packs_collect"))

    def test_guard_fails_closed_without_the_app(self) -> None:
        """#81/AC-7: no ARGOS_APP_ID or no key and skill-packs filled is an error with a clear message."""
        step = step_by_id("packs_guard")
        self.assertIn("vars.ARGOS_APP_ID", step)
        self.assertIn("HAS_APP_KEY", step)
        self.assertIn("::error::", run_body(step))
        self.assertIn("exit 1", run_body(step))
        self.assertIn("skill-packs", run_body(step))

    def test_script_comes_from_the_reusable_not_from_the_head(self) -> None:
        """#81/AC-8: downloaded at job.workflow_sha into RUNNER_TEMP; every call runs that copy."""
        step = step_by_id("packs_script")
        self.assertIn("WORKFLOW_SHA: ${{ job.workflow_sha }}", step)
        body = run_body(step)
        self.assertRegex(body, r"\^\[0-9a-f\]\{40\}\$")
        self.assertIn("exit 1", body)
        self.assertIn("repos/barte-ai-services/.github/contents/.github/scripts/argos_skill_packs.py?ref=$WORKFLOW_SHA", body)
        self.assertIn("application/vnd.github.raw", body)
        self.assertIn("$RUNNER_TEMP/argos-skill-packs-bin/argos_skill_packs.py", body)
        every_run = "\n".join(run_body(s) for s in review_steps())
        calls = re.findall(r"python3\b[^\n]*argos_skill_packs\.py", every_run)
        self.assertTrue(calls)
        for call in calls:
            self.assertTrue(call.startswith('python3 -I "$RUNNER_TEMP/argos-skill-packs-bin/argos_skill_packs.py'), call)
        self.assertNotIn(".github/scripts/argos_skill_packs.py", every_run.replace("repos/barte-ai-services/.github/contents/.github/scripts/argos_skill_packs.py", ""))

    def test_new_actions_are_pinned_by_a_full_sha(self) -> None:
        """#81/AC-2: the two new tokens use the pinned create-github-app-token, with no continue-on-error."""
        for step_id, repositories in (("packs_forge_token", "barte-forge"), ("packs_source_token", "${{ steps.packs_resolve.outputs.repos }}")):
            step = step_by_id(step_id)
            with self.subTest(step=step_id):
                self.assertRegex(step, rf"uses: actions/create-github-app-token@{APP_TOKEN_SHA} # v3\.3\.0")
                self.assertIn("app-id: ${{ vars.ARGOS_APP_ID }}", step)
                self.assertIn("private-key: ${{ inputs.environment != '' && secrets.ARGOS_APP_PRIVATE_KEY || inputs.environment == '' && secrets.argos-app-private-key || '' }}", step)
                self.assertIn("owner: ${{ github.repository_owner }}", step)
                self.assertIn(f"repositories: {repositories}", step)
                self.assertIn("permission-contents: read", step)
                self.assertNotIn("continue-on-error", step)
        for step in pack_steps():
            for ref in re.findall(r"uses: ([^\s]+)", step):
                self.assertRegex(ref, r"@[0-9a-f]{40}$")

    def test_resolve_pins_the_forge_main_to_a_sha_and_logs_it(self) -> None:
        """#81/AC-2: main of barte-forge becomes a commit sha, validated, logged, and the marketplace is read at it."""
        step = step_by_id("packs_resolve")
        body = run_body(step)
        self.assertIn("GH_TOKEN: ${{ steps.packs_forge_token.outputs.token }}", step)
        self.assertIn("SKILL_PACKS: ${{ inputs.skill-packs }}", step)
        self.assertIn("commits/main", body)
        self.assertRegex(body, r"\^\[0-9a-f\]\{40\}\$")
        self.assertIn("marketplace.json", body)
        self.assertIn("application/vnd.github.raw", body)
        self.assertIn("echo", body)
        self.assertIn("repos=", body)
        self.assertIn("$GITHUB_OUTPUT", body)

    def test_collect_downloads_pinned_tarballs_and_makes_the_pack_read_only(self) -> None:
        """#81/AC-2: each ref becomes a sha, the tarball lands outside the checkout, the pack is read-only."""
        step = step_by_id("packs_collect")
        body = run_body(step)
        self.assertIn("GH_TOKEN: ${{ steps.packs_source_token.outputs.token }}", step)
        self.assertRegex(body, r"\^\[0-9a-f\]\{40\}\$")
        self.assertIn("/tarball/", body)
        self.assertIn("$RUNNER_TEMP/argos-skill-packs-src", body)
        self.assertIn("$RUNNER_TEMP/argos-skill-packs", body)
        self.assertIn("chmod -R a-w", body)
        self.assertIn("dir=", body)

    def test_no_input_is_interpolated_into_a_script(self) -> None:
        """#81/AC-2: values reach the scripts by env, never as ${{ }} inside a run: block."""
        self.assertNotIn("${{ inputs.skill-packs", "\n".join(run_body(s) for s in review_steps()))
        for step in pack_steps():
            self.assertNotIn("${{", run_body(step))

    def test_the_container_gets_the_pack_only_inside_the_if(self) -> None:
        """#81/AC-1, #81/AC-2: flag and mount exist only inside `if [ -n "$ARGOS_SKILL_PACKS_DIR" ]`; the call expands the arrays."""
        step = step_by_id("argos")
        self.assertIn("ARGOS_SKILL_PACKS_DIR: ${{ steps.packs_collect.outputs.dir }}", step)
        opening = 'if [ -n "$ARGOS_SKILL_PACKS_DIR" ]; then'
        self.assertIn(opening, step)
        block = step.split(opening, 1)[1].split("\n          fi\n", 1)[0]
        self.assertIn('packs_mount=(-v "$ARGOS_SKILL_PACKS_DIR:/github/skill-packs:ro")', block)
        self.assertIn("packs_arg=(--skill-packs /github/skill-packs)", block)
        outside = step.replace(block, "")
        self.assertNotIn("/github/skill-packs", outside)
        self.assertNotIn("--skill-packs", outside)
        self.assertIn("packs_mount=()", step)
        self.assertIn("packs_arg=()", step)
        self.assertIn('"${packs_mount[@]}"', step)
        self.assertIn('"${packs_arg[@]}"', step)

    def test_forge_and_source_tokens_never_reach_the_argos_step(self) -> None:
        """#81/AC-2: neither token is in the env of the Argos step, in its script or in the docker run."""
        step = step_by_id("argos")
        for token in ("packs_forge_token", "packs_source_token"):
            self.assertNotIn(token, step)
        env_of_argos = step.split("        env:\n", 1)[1].split("        run: |", 1)[0]
        self.assertNotIn("packs_", env_of_argos.replace("steps.packs_collect.outputs.dir", ""))
        for other in review_steps():
            if "id: argos" in other or "packs_" not in other:
                continue
            if re.search(r"^        id: packs_(forge|source)_token$", other, re.M):
                continue
        for step_id in ("packs_guard", "packs_script", "packs_forge_token", "packs_source_token"):
            self.assertNotIn("steps.packs_forge_token.outputs.token", step_by_id(step_id))

    def test_header_and_template_document_the_input(self) -> None:
        """#81/AC-1: the activation example and the template carry the commented line."""
        self.assertRegex(WORKFLOW, r"(?m)^#\s+skill-packs: barte-review")
        self.assertRegex(TEMPLATE, r"(?m)^\s*#\s*skill-packs: barte-review")
        header = WORKFLOW.split("\non:\n", 1)[0]
        for word in ("marketplace", "git-subdir", "reviewing-", "falha fechada"):
            self.assertIn(word, header)

    def test_scripts_test_runs_this_module(self) -> None:
        """#81/AC-1: the job exists, runs this module, and a change to argos.yml triggers it."""
        self.assertRegex(SCRIPTS_TEST, r"(?m)^  argos-skill-packs:$")
        self.assertIn("python3 -m unittest discover -s .github/scripts -p argos_skill_packs_test.py -v", SCRIPTS_TEST)
        self.assertIn('- ".github/workflows/argos.yml"', SCRIPTS_TEST)
        self.assertIn("argos.yml, #81:", SCRIPTS_TEST)


if __name__ == "__main__":
    unittest.main()
