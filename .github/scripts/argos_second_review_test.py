"""The second automated review, focused on one risk (#173).

Runs argos_second_review.py on a real git history, against the fake `gh` of argos-merge-gate-fake/ and the
fake `docker` of argos-second-review-fake/, and reads the jobs of .github/workflows/argos.yml around it.
What it posts goes back through argos_merge_gate.py, as the merge job and the herald read it.
Standard library only; needs git and jq on the PATH.

    python3 -m unittest discover -s .github/scripts -p argos_second_review_test.py -v
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import argos_second_review
from argos_merge_gate_test import HOLD_FOR_HUMAN, NO_DECISION, OLD, RISKS, ci, condition, deleted, second, state
from argos_permissions_test import jobs, permissions
from argos_second_review import AREAS, areas_of

# Any: JSON in the shape of the GitHub API's answers, and of the model's. (#173)
Json = dict[str, Any]

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "argos_second_review.py"
GATE = HERE / "argos_merge_gate.py"
KEY = "sk-ant-oat01-not-a-real-key"
FINDING = {"severity": "blocking", "title": "A migração apaga a coluna em uso", "file": "db/migrations/1.sql", "line": 3}


def ending(verdict: str, findings: object) -> str:
    """How the model ends its text: the verdict line, then the block of findings. (#173)"""
    return f"Verdict: {verdict}\n\n```findings\n{json.dumps(findings, ensure_ascii=False)}\n```"


def answered(verdict: str, findings: list[Json], narration: str) -> Json:
    """What the runtime prints for a text: `summary` is all of it, the other fields are what it read there. (#173)"""
    return {"verdict": verdict, "findings": findings, "summary": f"{narration}\n\n{ending(verdict, findings)}\n"}


APPROVES = answered("approve", [], "Li a migração inteira.")
REFUSES = answered("request_changes", [FINDING], "A coluna ainda é lida.")


class SecondReview(unittest.TestCase):
    """A pull request with one migration, over a base that moved on."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pr = self.root / "pr"
        self.pr.mkdir()
        self.git("init", "-q", "-b", "main")
        self.fork = self.commit({"README.md": "x\n", "CLAUDE.md": "read by the model as data\n"})
        self.git("checkout", "-qb", "feat")
        self.head = self.commit({
            "db/migrations/1.sql": "alter table a drop column b;\n", ".claude/settings.json": "{}", ".mcp.json": "{}",
            "sub/.claude/agents/a.md": "x", "CLAUDE.local.md": "x", "AGENTS.md": "x", "sub/Claude.md": "x", "sub/deep/agents.MD": "x",
            "sub/.Claude/commands/b.md": "x", "sub/.MCP.json": "{}",
        })
        self.git("checkout", "-q", "main")
        self.base = self.commit({"other": "moved\n"})
        self.git("checkout", "-q", "feat")

    def git(self, *args: str) -> str:
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null"}
        command = ["git", "-C", str(self.pr), "-c", "user.name=t", "-c", "user.email=t@example.com", *args]
        return subprocess.run(command, env=env, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files: dict[str, str]) -> str:
        for name, content in files.items():
            (self.pr / name).parent.mkdir(parents=True, exist_ok=True)
            (self.pr / name).write_text(content)
        self.git("add", "-A")
        self.git("commit", "-qm", "x")
        return self.git("rev-parse", "HEAD")

    # Any: each change replaces one JSON value of the fake state, of any shape. (#173)
    def given(self, *comments: Json, **changes: Any) -> Json:
        pull = {"head": {"sha": self.head, "repo": {"full_name": "o/r"}}}
        return state(pull=pull, comments=list(comments), **{"merge_base": self.fork, **changes})

    # Any: each change is one argument of ci(), of its own type. (#173)
    def first(self, decision: str | None = HOLD_FOR_HUMAN, **changes: Any) -> Json:
        return ci(decision=decision, **{"commit": self.head, **changes})

    def said(self, verdict: str, commit: str | None = None) -> Json:
        """An opinion of the second review on the diff this pull request has."""
        comment = second(verdict, commit=commit or self.head)
        comment["body"] = comment["body"].replace("b" * 40, self.fork)
        return comment

    def environment(self, given: Json, **env: str) -> dict[str, str]:
        (self.root / "state.json").write_text(json.dumps(given))
        fakes = f"{HERE / 'argos-merge-gate-fake'}:{HERE / 'argos-second-review-fake'}"
        return {
            "PATH": f"{fakes}:{os.environ['PATH']}", "FAKE_GH_STATE": str(self.root / "state.json"),
            "FAKE_GH_LOG": str(self.root / "gh.log"), "FAKE_DOCKER_LOG": str(self.root / "docker.json"),
            "RUNNER_TEMP": str(self.root), "GITHUB_OUTPUT": str(self.root / "output"), "REPO": "o/r", "PR": "5",
            "BASE": self.base, "HEAD": self.head, **env,
        }

    def execute(self, step: str, given: Json, **env: str) -> subprocess.CompletedProcess[str]:
        (self.root / "output").write_text("")
        (self.root / "gh.log").write_text("")
        command = [sys.executable, "-I", str(SCRIPT), step]
        return subprocess.run(command, cwd=self.pr, env=self.environment(given, **env), capture_output=True, text=True)

    def plan(self, given: Json, **env: str) -> dict[str, str]:
        done = self.execute("plan", given, GH_TOKEN="job", **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return dict(row.split("=", 1) for row in (self.root / "output").read_text().splitlines())

    def review(self, answer: Json | str, areas: str = "data", **env: str) -> subprocess.CompletedProcess[str]:
        """The step that runs the model, which has no token of GitHub."""
        out = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
        docker = json.dumps({"out": out, "code": int(env.pop("code", "0")), "err": env.pop("err", "")})
        run = {"CLAUDE_KEY": KEY, "ARGOS_IMAGE": "image@sha256:0", "ARGOS_MODEL": "", "AREAS": areas, "FAKE_DOCKER_STATE": docker}
        return self.execute("review", {}, **{**run, **env})

    def publish(self, given: Json, **env: str) -> subprocess.CompletedProcess[str]:
        return self.execute("publish", given, **{"GH_TOKEN": "app", "MERGE_BASE": self.fork, "AREAS": "data", **env})

    def comment(self) -> str:
        return (self.root / "gh.log.body").read_text(encoding="utf-8")

    def gate(self, given: Json) -> str:
        env = self.environment(given, GH_TOKEN="job", REQUIRE_RUN="true")
        return subprocess.run([sys.executable, "-I", str(GATE)], env=env, capture_output=True, text=True).stdout.strip()

    def posted(self, answer: Json, *before: Json) -> tuple[str, Json]:
        """What goes out for an answer, and the pull request with it."""
        self.assertEqual(self.review(answer).returncode, 0)
        done = self.publish(self.given(self.first(), *before))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = self.comment()
        return text, self.given(self.first(), *before, {**second(), "body": text})


class Plan(SecondReview):
    def test_auto_merge_runs_no_second_review(self) -> None:
        """#173/AC-1"""
        self.assertEqual(self.plan(self.given(self.first("auto_merge: risco=low"))), {"run": "false"})

    def test_any_other_answer_runs_it_on_this_head(self) -> None:
        """#173/AC-2: also when the Decisor did not answer, or cannot be read."""
        for decision in (*RISKS, *NO_DECISION):
            with self.subTest(decision=decision):
                self.assertEqual(self.plan(self.given(self.first(decision)))["run"], "true")
                self.assertEqual(self.plan(self.given(self.first(decision)))["areas"], "data")

    def test_it_runs_only_after_an_approve_of_this_head_that_the_app_wrote(self) -> None:
        """#173/AC-2"""
        forged = {**self.first(), "user": {"login": "writer"}}
        for name, given in {
            "no opinion": self.given(), "another account": self.given(forged), "edited": self.given(self.first(), editors=["writer"]),
            "asked for changes": self.given(self.first(verdict="request_changes", blocking=1)),
            "blocker": self.given(self.first(blocking=1)), "fixed": self.given(self.first("fixed: rodada 1")),
            "another commit": self.given(self.first(commit=OLD)),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.plan(given), {"run": "false"})

    def test_an_inherited_approve_runs_it_once_for_the_same_diff(self) -> None:
        """#173/AC-2 #173/AC-3"""
        reviewed = self.head
        inherited = self.first(commit=reviewed)
        self.git("merge", "-q", "--no-edit", "main")
        self.head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.plan(self.given(inherited), INHERITED="true")["run"], "true")
        for verdict in ("approve", "request_changes"):
            self.assertEqual(self.plan(self.given(inherited, self.said(verdict, reviewed)), INHERITED="true"), {"run": "false"})
            # An opinion about that commit over another base is about another diff. (#173)
            another_base = second(verdict, commit=reviewed)
            self.assertEqual(self.plan(self.given(inherited, another_base), INHERITED="true")["run"], "true")

    def test_the_same_diff_is_not_reviewed_until_it_passes(self) -> None:
        """#173/AC-4: an opinion stands. A new commit, or another base, is another diff."""
        for verdict in ("approve", "request_changes"):
            self.assertEqual(self.plan(self.given(self.first(), self.said(verdict))), {"run": "false"})
            self.assertEqual(self.plan(self.given(self.first(), self.said(verdict, OLD)))["run"], "true")
            another_base = second(verdict, commit=self.head)
            self.assertEqual(self.plan(self.given(self.first(), another_base))["run"], "true")

    def test_it_stops_after_three_commits(self) -> None:
        """#173/AC-6: counted only in what the Argos app wrote, once per commit, and only when it asked for changes."""
        refused = [self.said("request_changes", digit * 40) for digit in "123"]
        self.assertEqual(self.plan(self.given(self.first(), *refused)), {"run": "false"})
        for name, comments in {
            "two": refused[:2], "two, twice": refused[:2] * 2, "approves": [self.said("approve", d * 40) for d in "123"],
            "another account": [{**c, "user": {"login": "writer"}} for c in refused],
        }.items():
            with self.subTest(name):
                self.assertEqual(self.plan(self.given(self.first(), *comments))["run"], "true")

    def test_it_does_not_run_after_a_comment_of_the_argos_was_edited_or_deleted(self) -> None:
        """#173/AC-4: a person decides then."""
        self.assertEqual(self.plan(self.given(self.first(), second(commit=OLD)))["run"], "true")
        for changes in ({"edited": {"N2": "writer"}}, {"events": [deleted("writer", "argos-by-ahrena")]}):
            with self.subTest(changes=list(changes)):
                self.assertEqual(self.plan(self.given(self.first(), second(commit=OLD), **changes)), {"run": "false"})

    def test_what_cannot_be_read_fails_the_job(self) -> None:
        """#173/AC-5"""
        done = self.execute("plan", self.given(self.first(), deny=["issues/5/comments"]), GH_TOKEN="job")
        self.assertEqual(done.returncode, 1)
        self.assertEqual((self.root / "output").read_text(), "")


UNAVAILABLE = (
    "hold_for_human: Decisor indisponível (429 quota of the day used up)",
    "hold_for_human: Decisor indisponível (timeout)",
    "hold_for_human: sem decisor",
)
RISK_PATHS = {
    "src/auth/login.ts": "security", "lib/secrets.py": "security", "app/permissions.py": "permissions",
    "infra/iam/policy.json": "permissions", "db/migrations/0002_x.py": "data", "alembic/versions/1.py": "data",
    ".github/workflows/deploy.yml": "supply_chain", ".github/actions/setup/action.yml": "supply_chain",
}
# Paths that areas_of reads as a risk of their own, but that the fixed rule of #182 does not send. (#182)
PLAIN_PATHS = ("src/orders/total.py", "docs/guide.md", "src/api/orders.py", "package-lock.json", "main.tf")


class Rule(SecondReview):
    """The Decisor answered, failed, or could not answer at all. (#182)"""

    def change(self, files: dict[str, str]) -> None:
        """This pull request becomes one commit with these files over the fork point."""
        self.git("checkout", "-q", "-B", "other", self.fork)
        self.head = self.commit(files)

    def test_a_risk_runs_it_and_no_risk_does_not(self) -> None:
        """#182/AC-1"""
        self.change({"src/orders/total.py": "x\n"})
        self.assertEqual(self.plan(self.given(self.first(HOLD_FOR_HUMAN))),
                         {"run": "true", "areas": "behavior", "base": self.fork, "rule": "decisor"})
        self.assertEqual(self.plan(self.given(self.first("auto_merge: risco=low"))), {"run": "false"})

    def test_an_answer_on_the_retry_decides(self) -> None:
        """#182/AC-2: the runtime asks again; what reaches the comment is the answer, and it decides."""
        self.change({"db/migrations/0002_x.py": "x\n"})
        self.assertEqual(self.plan(self.given(self.first("auto_merge: risco=low"))), {"run": "false"})
        self.change({"src/orders/total.py": "x\n"})
        self.assertEqual(self.plan(self.given(self.first(HOLD_FOR_HUMAN)))["rule"], "decisor")

    def test_a_failed_decisor_sends_a_risky_change_to_the_second_review(self) -> None:
        """#182/AC-3"""
        for path, area in RISK_PATHS.items():
            for decision in UNAVAILABLE:
                with self.subTest(path=path, decision=decision):
                    self.change({path: "x\n", "src/orders/total.py": "x\n"})
                    self.assertEqual(self.plan(self.given(self.first(decision))),
                                     {"run": "true", "areas": area, "base": self.fork, "rule": "risk_area"})

    def test_a_failed_decisor_lets_any_other_change_go_on_without_it(self) -> None:
        """#182/AC-3"""
        for path in PLAIN_PATHS:
            for decision in UNAVAILABLE:
                with self.subTest(path=path, decision=decision):
                    self.change({path: "x\n"})
                    self.assertEqual(self.plan(self.given(self.first(decision))),
                                     {"run": "false", "release": "true", "base": self.fork, "rule": "no_risk_area"})

    def test_an_answer_that_cannot_be_read_still_runs_it(self) -> None:
        """#182/AC-3: only a Decisor that said it was unavailable falls to the rule; anything else is not read as safe."""
        self.change({"src/orders/total.py": "x\n"})
        for decision in NO_DECISION:
            with self.subTest(decision=decision):
                self.assertEqual(self.plan(self.given(self.first(decision)))["rule"], "decisor")

    def test_the_release_is_a_comment_of_the_app_that_the_gate_and_the_verdict_read(self) -> None:
        """#182/AC-3 #182/AC-4"""
        self.change({"docs/guide.md": "x\n"})
        first = self.first(UNAVAILABLE[0])
        done = self.execute("release", self.given(first), GH_TOKEN="app", MERGE_BASE=self.fork)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = self.comment()
        self.assertTrue(text.startswith(f"<!-- argos-second-review commit={self.head} base={self.fork} verdict=approve -->\n"))
        self.assertIn("Decisor ficou indisponível", text)
        self.assertIn("regra fixa", text)
        self.assertIn("nenhuma área de risco", text)
        # What the Decisor's provider answered is not repeated. (#182)
        self.assertNotIn("429", text)
        self.assertNotIn("quota", text)
        after = self.given(first, {**second(), "body": text})
        self.assertTrue(self.gate(after).startswith("approve "), self.gate(after))
        self.assertEqual(self.plan(after)["run"], "false")
        self.assertNotIn("release", self.plan(after))

    def test_the_release_posts_nothing_when_the_rule_does_not_release(self) -> None:
        """#182/AC-3: a risky change, an answer of the Decisor, or no approve: nothing goes out."""
        self.change({"src/auth/login.ts": "x\n"})
        for given in (self.given(self.first(UNAVAILABLE[0])), self.given(self.first(HOLD_FOR_HUMAN)), self.given()):
            done = self.execute("release", given, GH_TOKEN="app", MERGE_BASE=self.fork)
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertNotIn("POST", (self.root / "gh.log").read_text())

    def test_the_release_must_go_out_as_the_app(self) -> None:
        """#182/AC-3"""
        self.change({"docs/guide.md": "x\n"})
        given = self.given(self.first(UNAVAILABLE[0]), posts_as="github-actions[bot]")
        self.assertEqual(self.execute("release", given, GH_TOKEN="app", MERGE_BASE=self.fork).returncode, 1)

    def test_the_second_review_says_why_it_ran(self) -> None:
        """#182/AC-4"""
        self.assertEqual(self.review(APPROVES).returncode, 0)
        for rule, says in {
            "risk_area": ("Decisor ficou indisponível", "regra fixa", "dados"),
            "decisor": ("o Decisor não respondeu `auto_merge`",),
        }.items():
            with self.subTest(rule):
                self.assertEqual(self.review(APPROVES).returncode, 0)
                done = self.publish(self.given(self.first()), RULE=rule)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                for text in says:
                    self.assertIn(text, self.comment())


class Areas(unittest.TestCase):
    def test_the_changed_paths_name_the_risk(self) -> None:
        """#173/AC-2"""
        for path, area in {
            "src/auth/login.ts": "security", "lib/webhook.py": "security", "infra/iam/main.json": "permissions", "app/roles.py": "permissions",
            "db/migrations/0001_x.py": "data", "q/report.sql": "data", "package-lock.json": "supply_chain", "svc/Dockerfile": "supply_chain",
            ".github/workflows/ci.yml": "supply_chain", "main.tf": "reliability", "src/queue/consumer.go": "reliability",
            "openapi/v1.yaml": "contract", "src/api/orders.py": "contract",
        }.items():
            with self.subTest(path):
                self.assertIn(area, areas_of(HOLD_FOR_HUMAN, [path]))

    def test_paths_that_say_nothing_get_the_default(self) -> None:
        """#173/AC-2"""
        for paths in ([], ["README.md"], ["src/author.py", "docs/authority.md", "src/rolex.ts"]):
            self.assertEqual(areas_of(HOLD_FOR_HUMAN, paths), ["behavior"], paths)

    def test_every_area_is_listed_once_and_in_order(self) -> None:
        self.assertEqual(areas_of("", ["a.sql", "auth/x", "b.sql", "auth/y"]), ["security", "data"])

    def test_the_area_the_decisor_names_wins(self) -> None:
        """#173/AC-2: once its answer carries one. An area nobody knows is not one."""
        self.assertEqual(areas_of("hold_for_human: area=permissions, risco=high", ["a.sql"]), ["permissions"])
        self.assertEqual(areas_of("hold_for_human: risk_area=contract", ["a.sql"]), ["contract"])
        self.assertEqual(areas_of("hold_for_human: area=unknown", ["a.sql"]), ["data"])


class Model(SecondReview):
    def seen(self) -> Json:
        value: Json = json.loads((self.root / "docker.json").read_text())
        return value

    def test_the_model_gets_the_diff_and_the_risk_and_no_first_conclusion(self) -> None:
        """#173/AC-2"""
        self.assertEqual(self.review(APPROVES, areas="data,security").returncode, 0)
        seen = self.seen()
        policy = seen["files"]["/etc/claude-code/CLAUDE.md"]
        self.assertIn(AREAS["data"].focus, policy)
        self.assertIn(AREAS["security"].focus, policy)
        self.assertNotIn(AREAS["contract"].focus, policy)
        self.assertNotRegex(policy, r"Argos|Decisor|auto_merge|primeira revisão|aprovou")
        self.assertIn("+alter table a drop column b;", seen["files"]["/github/pr.diff"])
        # The diff is the pull request's, not what the base gained since. (#173)
        self.assertNotIn("moved", seen["files"]["/github/pr.diff"])
        self.assertEqual(seen["args"][-4:], ["--pr", "5", "--changed", f"{self.base}...{self.head}"])

    def test_the_container_has_the_models_key_and_no_other_credential(self) -> None:
        """#173/AC-2"""
        self.review(APPROVES, GH_TOKEN="job", CLOUDFLARE_API_TOKEN="cf")
        seen = self.seen()
        self.assertEqual({name for name in seen["env"] if not name.startswith("GIT_CONFIG_")}, {"CLAUDE_CODE_OAUTH_TOKEN", "ARGOS_MODEL"})
        self.assertEqual(seen["env"]["CLAUDE_CODE_OAUTH_TOKEN"], KEY)
        self.assertNotIn(KEY, " ".join(seen["args"]))
        self.assertTrue(all(volume.endswith(":ro") for volume in seen["volumes"]), seen["volumes"])
        self.assertIn("--read-only", seen["args"])
        denied = json.loads(seen["files"]["/etc/claude-code/managed-settings.json"])["permissions"]["deny"]
        self.assertLessEqual({"Bash", "WebFetch", "WebSearch", "Edit", "Write", "NotebookEdit", "Read(//proc/**)"}, set(denied))

    def test_what_claude_code_would_load_from_the_head_is_not_there(self) -> None:
        self.review(APPROVES)
        self.assertEqual(self.seen()["repo"], ["README.md", "db", "db/migrations", "db/migrations/1.sql", "sub", "sub/deep"])
        # Only the copy loses it, and the diff still shows it. (#173)
        self.assertIn("+++ b/sub/Claude.md", self.seen()["files"]["/github/pr.diff"])
        self.assertTrue((self.pr / ".claude" / "settings.json").exists())

    def test_an_answer_that_is_not_an_opinion_fails_and_leaves_none(self) -> None:
        """#173/AC-5"""
        cases: dict[str, tuple[Json | str, dict[str, str]]] = {
            "did not run": ({"verdict": "comment", "findings": [], "summary": "Argos não rodou: timeout"}, {}),
            "not JSON": ("oops", {}), "a list": ("[]", {}), "nothing": ("", {}), "unknown verdict": ({"verdict": "ok", "findings": []}, {}),
            "no findings": ({**APPROVES, "findings": None}, {}), "no text": ({"verdict": "approve", "findings": []}, {}),
            "approves a blocking finding": (answered("approve", [FINDING], "x"), {}),
            "the container failed": (APPROVES, {"code": "1"}), "no key": (APPROVES, {"CLAUDE_KEY": ""}),
            "the key in the answer": (answered("approve", [], f"key {KEY}"), {}),
        }
        for name, (answer, env) in cases.items():
            with self.subTest(name):
                done = self.review(answer, **env)
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("::error::", done.stdout)
                self.assertNotIn(KEY, done.stdout + done.stderr)
                self.assertFalse((self.root / "second-review.json").exists())

    def test_only_a_text_that_ends_with_one_verdict_and_its_findings_is_an_opinion(self) -> None:
        """#173/AC-5: the fields the runtime read are not enough, and they say what the text says."""
        end, warning = ending("approve", []), {**FINDING, "severity": "warning"}
        for name, text in {
            "cut before the verdict": "Li a migração", "cut after the verdict": "Verdict: approve", "cut inside the findings": end[:-3],
            "text after the findings": f"{end}\nMais uma coisa.", "text between them": end.replace("\n\n", "\n\nNada.\n\n"),
            "two verdicts": f"Verdict: approve\n\n{end}", "two that differ": f"**Veredito**: request_changes\n{end}",
            "a verdict after a carriage return": f"x\rVerdict: request_changes\n{end}", "two blocks": f"{end}\n{end.split(chr(10), 2)[2]}",
            "a word nobody knows": end.replace("approve", "approve_later"), "no JSON": end.replace("[]", "nenhum"),
            "not a list": end.replace("[]", "{}"), "not findings": ending("approve", ["x"]),
            "another severity": ending("approve", [{**FINDING, "severity": "high"}]), "no title": ending("approve", [{**warning, "title": " "}]),
            "blocking": ending("approve", [FINDING]), "a finding the fields lack": ending("approve", [warning]),
            "another verdict than the fields": ending("request_changes", []), "nothing": "",
        }.items():
            with self.subTest(name), self.assertRaises(argos_second_review.NotConcluded):
                argos_second_review.opinion({"verdict": "approve", "findings": [], "summary": text})
        said = argos_second_review.opinion(answered("request_changes", [warning, FINDING], "Li.").copy())
        self.assertEqual((said.approved, said.findings, said.narration), (False, (warning, FINDING), "Li."))
        spaced = {**APPROVES, "summary": "Li.\n\n**Verdict:** `approve`\n``` findings\n[]\n```\n\n"}
        self.assertTrue(argos_second_review.opinion(spaced).approved)

    def test_what_the_container_logs_is_plain_text_in_the_jobs_log(self) -> None:
        """#173/AC-2: the runner takes no command from it."""
        done = self.review(APPROVES, err=f"read ::error:::x\n::add-mask::y\n##[group]z\n{KEY}\nend\n")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("error", done.stderr)
        self.assertTrue(done.stderr.rstrip().endswith("end"))
        self.assertNotRegex(done.stderr, r"::|##\[")
        self.assertNotIn(KEY, done.stderr)

    def test_a_model_that_hangs_is_killed_and_fails(self) -> None:
        """#173/AC-5"""
        env = self.environment({}, CLAUDE_KEY=KEY, ARGOS_IMAGE="i", AREAS="data", FAKE_DOCKER_STATE=json.dumps({"out": "", "hang": 30}))
        with (
            mock.patch.dict(os.environ, env), mock.patch.object(argos_second_review, "MODEL_SECONDS", 1),
            mock.patch("os.getcwd", return_value=str(self.pr)), self.assertRaises(argos_second_review.NotConcluded),
        ):
            argos_second_review.review()
        self.assertTrue((self.root / "docker.killed").exists())

    def test_a_diff_that_does_not_fit_is_not_approved(self) -> None:
        """#173/AC-5"""
        self.head = self.commit({"big.txt": "x\n" * (argos_second_review.DIFF_CAP // 2)})
        self.assertEqual(self.review(APPROVES).returncode, 1)

    def test_running_again_recovers(self) -> None:
        """#173/AC-5: the failure left no opinion, so it runs again and is not a round."""
        self.assertEqual(self.review("oops").returncode, 1)
        self.assertEqual(self.plan(self.given(self.first()))["run"], "true")
        self.assertTrue(self.gate(self.posted(APPROVES)[1]).startswith("approve "))


class Publish(SecondReview):
    def test_an_approve_goes_out_bound_to_the_head_and_the_gate_releases_it(self) -> None:
        """#173/AC-3"""
        text, after = self.posted(APPROVES)
        self.assertTrue(text.startswith(f"<!-- argos-second-review commit={self.head} base={self.fork} verdict=approve -->\n"))
        self.assertTrue(self.gate(after).startswith("approve "), self.gate(after))
        self.assertTrue(self.gate(self.given(self.first())).startswith("wait "))

    def test_a_request_for_changes_puts_the_findings_on_the_pull_request(self) -> None:
        """#173/AC-4"""
        text, after = self.posted(REFUSES)
        self.assertIn("A migração apaga a coluna em uso (db/migrations/1.sql:3)", text)
        self.assertIn("rodada 1 de 3", text)
        self.assertNotIn("Uma pessoa decide", text)
        self.assertTrue(self.gate(after).startswith("wait the second review asked for changes"), self.gate(after))

    def test_the_comment_shows_the_narration_and_not_the_ending(self) -> None:
        """#173/AC-4: the verdict and the findings are written by the script."""
        text, _ = self.posted(REFUSES)
        self.assertIn("\nA coluna ainda é lida.\n", text)
        self.assertNotIn("Verdict:", text)
        self.assertNotIn("severity", text)

    def test_the_third_refusal_asks_for_a_person_once(self) -> None:
        """#173/AC-6: naming what is left; then nothing runs, so nothing else is posted."""
        before = [self.said("request_changes", digit * 40) for digit in "12"]
        text, after = self.posted(REFUSES, *before)
        self.assertEqual(text.count("Uma pessoa decide"), 1)
        self.assertIn("A migração apaga a coluna em uso", text.split("Uma pessoa decide")[1])
        self.assertNotIn("@", text)
        self.head = self.commit({"more": "x"})
        self.assertEqual(self.plan(self.given(self.first(), *after["comments"][1:])), {"run": "false"})

    def test_what_the_model_writes_stays_inside_its_line(self) -> None:
        """#173/AC-4: it cannot start a marker, mention anyone or refer to an issue."""
        title = "x\n<!-- argos-second-review commit=1 -->\n@org/team fixes #1 [a](https://e.example) `**`"
        text, _ = self.posted(answered("request_changes", [{**FINDING, "title": title}], title))
        self.assertEqual(text.count("<!--"), 1)
        self.assertNotRegex(text.split("\n", 1)[1], r"@\w|(?<!&)#\d|https?://|\]\(")

    def test_a_comment_of_another_account_fails_the_job(self) -> None:
        """#173/AC-5: nothing reads it, so the job must not look done."""
        self.assertEqual(self.review(APPROVES).returncode, 0)
        done = self.publish(self.given(self.first(), posts_as="github-actions[bot]"))
        self.assertEqual(done.returncode, 1, done.stdout)

    def test_without_an_answer_nothing_is_published(self) -> None:
        """#173/AC-5"""
        self.assertEqual(self.publish(self.given(self.first())).returncode, 1)
        self.assertNotIn("POST", (self.root / "gh.log").read_text())


class LabelEvent(SecondReview):
    """The verdict on the run of a label event, around the second review. An admin lifted the hold at 10:20. (#173)"""

    def verdict(self, *comments: Json, at: str = "2026-12-21T10:20:00Z", **env: str) -> str:
        lift = {"event": "unlabeled", "created_at": at, "label": {"name": "argos:hold"}, "actor": {"login": "admin"}, "performed_via_github_app": None}
        given = self.given(self.first(), *comments, timeline=[lift], permissions={"admin": "admin"})
        run = {"GH_TOKEN": "job", "ARGOS_RESULT": "skipped", "SECOND_RESULT": "skipped", **env}
        command = [sys.executable, "-I", str(HERE / "argos_verdict.py")]
        done = subprocess.run(command, cwd=self.pr, env=self.environment(given, **run), capture_output=True, text=True)
        self.assertEqual(done.returncode == 0, done.stdout.startswith("pass: "), done.stdout + done.stderr)
        return done.stdout

    def test_the_lift_passes_only_after_the_second_review_spoke(self) -> None:
        """#173/AC-5: the second review speaks at 10:25."""
        after = "2026-12-21T10:30:00Z"
        for name, line, passed in (
            ("no opinion yet", self.verdict(), False),
            ("no opinion yet, and a later label event", self.verdict(at=after), False),
            ("it approves", self.verdict(self.said("approve")), True),
            ("it asks for changes after the lift", self.verdict(self.said("request_changes")), False),
            ("it asked for changes before the lift", self.verdict(self.said("request_changes"), at=after), True),
            ("it did not conclude", self.verdict(ARGOS_RESULT="success", SECOND_RESULT="failure"), False),
        ):
            with self.subTest(name):
                self.assertEqual(line.startswith("pass: "), passed, line)


class Workflow(unittest.TestCase):
    """The jobs of argos.yml around the second review."""

    DUE = {
        "needs.review.result": "success", "needs.review.outputs.verdict": "approve", "needs.review.outputs.blocking": "0",
        "needs.review.outputs.fixed": "false", "needs.review.outputs.decision": HOLD_FOR_HUMAN,
    }

    def setUp(self) -> None:
        self.jobs = {name: "\n".join(lines) for name, lines in jobs().items()}
        self.job = self.jobs["second"]

    def steps(self) -> list[str]:
        return re.split(r"\n      - ", self.job[self.job.index("    steps:") :])[1:]

    def test_the_verdicts_of_a_head_are_published_one_at_a_time(self) -> None:
        """#173/AC-5: each reads what was said when it starts, so the last one published is about the final state."""
        group = re.search(r"    concurrency:\n      group: (.+)\n      cancel-in-progress: (\w+)\n", self.jobs["verdict"])
        assert group is not None
        self.assertEqual(group.group(2), "false")
        for part in ("argos-verdict-", "github.repository }}", "github.event.pull_request.number }}", "github.event.pull_request.head.sha }}"):
            self.assertIn(part, group.group(1))

    def test_the_job_starts_only_without_auto_merge(self) -> None:
        """#173/AC-1 #173/AC-2"""
        for decision in (*RISKS, "—", "", "later: x"):
            self.assertTrue(condition("second", {**self.DUE, "needs.review.outputs.decision": decision}), decision)
        for name, value in {
            "needs.review.outputs.decision": "auto_merge: risco=low", "needs.review.result": "failure", "needs.review.outputs.blocking": "1",
            "needs.review.outputs.verdict": "request_changes", "needs.review.outputs.fixed": "true",
        }.items():
            with self.subTest(name):
                self.assertFalse(condition("second", {**self.DUE, name: value}))

    def test_the_verdict_waits_for_it_and_always_runs(self) -> None:
        """#173/AC-2 #173/AC-5: nothing is published before, and a failed or cancelled job is told to the script."""
        verdict = self.jobs["verdict"]
        self.assertIn("    needs: [timing, review, second]\n", verdict)
        self.assertRegex(verdict, r"\n    if: (\$\{\{ )?always\(\)")
        self.assertIn("          SECOND_RESULT: ${{ needs.second.result }}\n", verdict)
        publishers = [name for name, text in self.jobs.items() if "name=argos/verdict" in text]
        self.assertEqual(publishers, ["verdict"])

    def test_the_gate_knows_the_job_by_its_name(self) -> None:
        """#173/AC-7"""
        self.assertIn('SECOND_JOB = "second-review"', GATE.read_text(encoding="utf-8"))
        self.assertIn("    name: second-review\n", self.job)

    def test_the_job_asks_for_nothing_an_old_caller_does_not_give(self) -> None:
        self.assertEqual(permissions(jobs()["second"]), {"contents": "read", "pull-requests": "read"})

    def test_the_model_runs_with_no_token_and_before_the_apps_exists(self) -> None:
        """#173/AC-2"""
        steps = self.steps()
        model = next(i for i, s in enumerate(steps) if "argos_second_review.py\" review" in s)
        app = next(i for i, s in enumerate(steps) if "create-github-app-token" in s)
        self.assertLess(model, app)
        self.assertNotIn("TOKEN:", steps[model])
        self.assertEqual(re.findall(r"secrets\.[\w-]+", steps[model]), ["secrets.claude-token"])
        self.assertIn("persist-credentials: false", steps[0])
        self.assertNotIn("continue-on-error", self.job)
        for i in (model, app + 1):
            self.assertIn("if: steps.plan.outputs.run == 'true'\n", steps[i])
        self.assertIn("if: steps.plan.outputs.run == 'true' || steps.plan.outputs.release == 'true'\n", steps[app])

    def test_the_rule_releases_with_the_apps_token_and_no_model(self) -> None:
        """#182/AC-3 #182/AC-6"""
        steps = self.steps()
        app = next(i for i, s in enumerate(steps) if "create-github-app-token" in s)
        release = next(i for i, s in enumerate(steps) if "argos_second_review.py\" release" in s)
        self.assertGreater(release, app)
        self.assertIn("if: steps.plan.outputs.release == 'true'\n", steps[release])
        self.assertIn("GH_TOKEN: ${{ steps.app.outputs.token }}", steps[release])
        self.assertIn("MERGE_BASE: ${{ steps.plan.outputs.base }}", steps[release])
        self.assertNotIn("secrets.", steps[release])
        publish = next(i for i, s in enumerate(steps) if "argos_second_review.py\" publish" in s)
        self.assertIn("RULE: ${{ steps.plan.outputs.rule }}", steps[publish])

    def test_both_reviews_run_the_same_image(self) -> None:
        # The review job runs `latest`; the second job keeps its digest of the same image until it moves too.
        images = {name: re.findall(r"ARGOS_IMAGE: (ghcr\.io/ahrenatechnology/ahrena-agents)[@:]\S+", text) for name, text in self.jobs.items()}
        self.assertEqual(len(images["review"]), 1)
        self.assertEqual(images["second"], images["review"])

    def test_the_script_comes_from_the_commit_of_the_reusable(self) -> None:
        self.assertIn("job.workflow_sha", self.job)
        self.assertIn("^[0-9a-f]{40}$", self.job)
        runs = re.findall(r"python3 .*", self.job)
        self.assertEqual(len(runs), 4)
        self.assertTrue(all(r.startswith('python3 -I "$RUNNER_TEMP/argos-second-bin/argos_second_review.py"') for r in runs), runs)

    def test_the_wait_is_bounded(self) -> None:
        """#173/AC-5"""
        minutes = re.search(r"    timeout-minutes: (\d+)\n", self.job)
        assert minutes is not None
        self.assertLessEqual(int(minutes.group(1)), 20)
        self.assertLess(argos_second_review.MODEL_SECONDS, int(minutes.group(1)) * 60)


if __name__ == "__main__":
    unittest.main()
