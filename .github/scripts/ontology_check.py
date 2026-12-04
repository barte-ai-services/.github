#!/usr/bin/env python3
"""Checks the project layers of a repository with the platform-ontology reader (barte-ai-services/platform-ontology#69).

Offline and stdlib only: ontology-check.yml installs the reader from the image and runs this script.

    ontology_check.py image IMAGE       the image must end in @sha256:<64 lowercase hex>
    ontology_check.py ontology PATH     the folder of the ontology inside the image: absolute, no `..`
    ontology_check.py python VERSION    the Python of the reader's venv: `3.12`
    ontology_check.py run --reader PATH --ontology DIR --projects GLOB [--summary FILE]

`run` expands GLOB (relative to the working folder) into folders and, for each project p, runs
`reader check ONTOLOGY --top p --extra <folder>`. A failing project does not stop the others. When the reader has a
`budget` subcommand, each passing project also gets its expressiveness budget, a table layer x field, in the summary.
A reader without `budget` (an image older than ADR-0003 of the platform-ontology) is a warning, not a failure.

Exit codes: 0 every project passed, 1 a project failed, 2 usage, a bad input, a glob with no folder or a reader
that answers `budget --help` in a way that is neither success nor argparse's "invalid choice".
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

# platform-ontology/#69: the reader's JSON, untyped by design
Json = dict[str, Any]

IMAGE_PATTERN = re.compile(r"[^\s@]+@sha256:[0-9a-f]{64}")
PYTHON_PATTERN = re.compile(r"3\.[0-9]{1,2}")
NO_BUDGET_WARNING = (
    "**Aviso:** a imagem do `platform-ontology` é anterior ao ADR-0003 e não tem o subcomando `budget`; "
    "o orçamento de expressividade não foi contado. O `check` rodou e o job não falha por isso."
)


class InputError(Exception):
    """A bad input or a reader that answers in a way this script cannot read: exit 2. `kind` is the condition, `value` the offender."""

    def __init__(self, kind: str, value: object) -> None:
        super().__init__(kind)
        self.kind = kind
        self.value = value

    def annotation(self) -> str:
        """The workflow command for the log: `!r` escapes line breaks, so the value cannot start another command."""
        return f"::error::{self.kind}: {self.value!r}"


@dataclass
class Result:
    project: str
    problems: list[Json] = field(default_factory=list)
    failure: str = ""
    budget: Json | None = None

    @property
    def passed(self) -> bool:
        return not self.problems and not self.failure


def valid_image(image: str) -> bool:
    return IMAGE_PATTERN.fullmatch(image) is not None


def check_absolute(path: str, what: str) -> None:
    if not path.startswith("/") or ".." in PurePosixPath(path).parts:
        raise InputError(f"{what} deve ser um caminho absoluto sem `..`", path)


def escape(text: object) -> str:
    """A table cell: the content comes from the caller's YAML, so no pipe, line break or tag survives."""
    out = str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return out.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def expand(pattern: str, root: Path) -> list[Path]:
    if not pattern or pattern.startswith("/"):
        raise InputError("o glob dos projetos não pode ser vazio nem absoluto", pattern)
    if ".." in PurePosixPath(pattern).parts:
        raise InputError("o glob dos projetos não pode conter `..`", pattern)
    folders = sorted(path for path in root.glob(pattern) if path.is_dir())
    if not folders:
        raise InputError("nenhuma pasta casa com o glob dos projetos", pattern)
    return folders


def has_budget(reader: str, root: Path) -> bool:
    done = subprocess.run([reader, "budget", "--help"], cwd=root, capture_output=True, text=True, check=False)
    if done.returncode == 0:
        return True
    if done.returncode == 2 and "invalid choice" in done.stderr:
        return False
    raise InputError("o leitor respondeu a `budget --help` com um código que não é ausência do subcomando; código", done.returncode)


def parse_list(text: str) -> list[Json] | None:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, list) and all(isinstance(item, dict) for item in data) else None


def check_project(reader: str, ontology: str, folder: Path, root: Path) -> Result:
    result = Result(project=folder.name)
    command = [reader, "check", ontology, "--top", folder.name, "--extra", str(folder.relative_to(root))]
    done = subprocess.run(command, cwd=root, stdout=subprocess.PIPE, stderr=None, text=True, check=False)
    problems = parse_list(done.stdout)
    if done.returncode not in (0, 1):
        result.failure = f"o leitor saiu com código {done.returncode}"
    elif problems is None:
        result.failure = "a saída do leitor é ilegível (não é uma lista JSON de problemas)"
    elif done.returncode == 1 and not problems:
        result.failure = "o leitor saiu com código 1 sem listar problemas"
    else:
        result.problems = problems
    return result


def read_budget(reader: str, ontology: str, folder: Path, root: Path) -> tuple[Json | None, str]:
    """The budget of a project, or the error that kept it from being read."""
    command = [reader, "budget", ontology, "--top", folder.name, "--extra", str(folder.relative_to(root))]
    done = subprocess.run(command, cwd=root, stdout=subprocess.PIPE, stderr=None, text=True, check=False)
    try:
        data = json.loads(done.stdout)
    except json.JSONDecodeError:
        data = None
    if done.returncode != 0 or not isinstance(data, dict):
        return None, f"o `budget` do leitor falhou (código {done.returncode}) ou a saída é ilegível"
    return data, ""


def constructs_text(constructs: Json) -> str:
    used = [f"{name} {count}" for name, count in constructs.items() if isinstance(count, int) and count > 0]
    return ", ".join(used) if used else "—"


def budget_rows(budget: Json) -> list[str]:
    rows = []
    for layer, fields in budget.items():
        for name, counted in fields.items():
            expressions = counted.get("expressions", 0)
            cells = (layer, name, expressions, constructs_text(counted.get("constructs", {})))
            rows.append("| " + " | ".join(escape(cell) for cell in cells) + " |")
    return rows


def problem_rows(problems: Sequence[Json]) -> list[str]:
    keys = ("rule", "file", "path", "message")
    return ["| " + " | ".join(escape(problem.get(key, "")) for key in keys) + " |" for problem in problems]


def project_section(result: Result) -> list[str]:
    status = "aprovado" if result.passed else "reprovado"
    lines = [f"### {escape(result.project)}: {status}", ""]
    if result.failure:
        lines += [escape(result.failure), ""]
    if result.problems:
        lines += ["| Regra | Arquivo | Caminho | Mensagem |", "|---|---|---|---|", *problem_rows(result.problems), ""]
    if result.budget is not None:
        lines += ["| Camada | Campo | Expressões | Construtos |", "|---|---|---|---|", *budget_rows(result.budget), ""]
    return lines


def render(results: Sequence[Result], notices: Sequence[str]) -> str:
    failed = [result for result in results if not result.passed]
    lines = ["## Camadas de projeto da ontologia", ""]
    lines.append(f"{len(results)} projeto(s) conferido(s), {len(failed)} reprovado(s).")
    lines.append("")
    for notice in notices:
        lines += [notice, ""]
    for result in results:
        lines += project_section(result)
    return "\n".join(lines)


def run(reader: str, ontology: str, projects: str, root: Path) -> tuple[int, str]:
    check_absolute(ontology, "--ontology")
    folders = expand(projects, root)
    budget_available = has_budget(reader, root)
    results: list[Result] = []
    for folder in folders:
        result = check_project(reader, ontology, folder, root)
        if result.passed and budget_available:
            result.budget, result.failure = read_budget(reader, ontology, folder, root)
        print(f"{json.dumps(result.project, ensure_ascii=False)}: {'aprovado' if result.passed else 'reprovado'}"
              f" ({len(result.problems)} problema(s){'; ' + result.failure if result.failure else ''})")
        results.append(result)
    text = render(results, [] if budget_available else [NO_BUDGET_WARNING])
    return (0 if all(result.passed for result in results) else 1), text


def append_summary(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text + "\n")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ontology_check.py")
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("image", "ontology", "python"):
        commands.add_parser(name).add_argument("value")
    command = commands.add_parser("run")
    command.add_argument("--reader", required=True)
    command.add_argument("--ontology", required=True)
    command.add_argument("--projects", required=True)
    command.add_argument("--summary", type=Path)
    return root


def main(argv: Sequence[str] | None = None, root: Path | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "image":
            if not valid_image(args.value):
                raise InputError("a imagem deve terminar em @sha256:<64 hexadecimais minúsculos>", args.value)
        elif args.command == "ontology":
            check_absolute(args.value, "a pasta da ontologia")
        elif args.command == "python":
            if PYTHON_PATTERN.fullmatch(args.value) is None:
                raise InputError("a versão do Python deve ser como 3.12", args.value)
        else:
            code, text = run(args.reader, args.ontology, args.projects, root or Path.cwd())
            if args.summary is not None:
                append_summary(args.summary, text)
            return code
    except InputError as error:
        print(error.annotation(), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
