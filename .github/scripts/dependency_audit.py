#!/usr/bin/env python3
"""Evaluates an osv-scanner JSON report against the exceptions file (barte-ai-services/.github#67).

Offline and stdlib only: dependency-audit.sh runs osv-scanner and pipes its `--format json` here.

Severity. A finding (one osv-scanner group: a vulnerability and its aliases, in one package) blocks when
  - its CVSS score (the group's `max_severity`) is 7.0 or more, or
  - the database severity of any of its records is HIGH or CRITICAL, or
  - there is neither a score nor a database severity (fail-closed: "sem severidade publicada").
MODERATE, MEDIUM and LOW are reported and do not fail.

Exceptions file, one per line: `ID | motivo | AAAA-MM-DD`. `#` comments and blank lines are ignored. The ID is the
vulnerability's id or any alias (CVE, GHSA, PYSEC, GO). The date is the review date: it is valid through that day and
the exception is expired from the next. The date has a ceiling of 90 days from today (UTC): an exception reviewed
later fails, naming its ID and the maximum date, and does not excuse its finding. A malformed line, an expired
exception and one beyond the ceiling fail the audit; an exception that matches nothing is a notice.

Exit codes: 0 pass, 1 a blocking finding or an expired, too-distant or malformed exception, 2 usage or unreadable input, a report
without a results list, or an osv-scanner exit 1 (--scanner-exit) with no finding found.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# #67: osv-scanner JSON, untyped by design
Json = dict[str, Any]

BLOCKING_SCORE = 7.0
BLOCKING_LABELS = {"HIGH", "CRITICAL"}
REPORT_LABELS = {"MODERATE", "MEDIUM", "LOW"}
NO_SEVERITY = "sem severidade publicada"
MAX_REVIEW_DAYS = 90  # #67: the ceiling of a review date, counted from today in UTC
LINE_FORMAT = "ID | motivo | AAAA-MM-DD"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class ExceptionEntry:
    """One line of the exceptions file."""

    vuln_id: str
    reason: str
    review: date
    line: int


@dataclass(frozen=True)
class Finding:
    ids: tuple[str, ...]
    package: str
    version: str
    ecosystem: str
    lockfile: str
    severity: str
    blocking: bool
    fixed: str
    excepted_by: ExceptionEntry | None


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    expired: list[ExceptionEntry] = field(default_factory=list)
    beyond: list[ExceptionEntry] = field(default_factory=list)
    ceiling: date | None = None
    unused: list[ExceptionEntry] = field(default_factory=list)
    malformed: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        blocking = any(f.blocking and f.excepted_by is None for f in self.findings)
        return blocking or bool(self.expired) or bool(self.beyond) or bool(self.malformed)


def parse_exceptions(text: str) -> tuple[list[ExceptionEntry], list[str]]:
    """Returns the exceptions and one message per malformed line."""
    found: list[ExceptionEntry] = []
    errors: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        problem = _line_problem(parts)
        if problem:
            errors.append(f"linha {number}: {problem} (formato: {LINE_FORMAT})")
            continue
        found.append(ExceptionEntry(parts[0], parts[1], date.fromisoformat(parts[2]), number))
    return found, errors


def _line_problem(parts: list[str]) -> str:
    if len(parts) != 3:
        return "esperava 3 campos separados por |"
    if not parts[0] or " " in parts[0]:
        return "identificador vazio ou com espaço"
    if not parts[1]:
        return "motivo vazio"
    if not DATE_RE.match(parts[2]):
        return f"data de revisão inválida: {parts[2]!r}"
    try:
        date.fromisoformat(parts[2])
    except ValueError:
        return f"data de revisão inválida: {parts[2]!r}"
    return ""


def _score(value: object) -> float | None:
    try:
        return float(str(value))
    except ValueError:
        return None


def classify(group: Json, records: list[Json]) -> tuple[str, bool]:
    """Returns the severity label to print and whether the finding blocks."""
    score = _score(group.get("max_severity", ""))
    labels = {
        str(r.get("database_specific", {}).get("severity", "")).upper()
        for r in records
    } - {""}
    if score is None and not labels:
        return NO_SEVERITY, True
    if (score is not None and score >= BLOCKING_SCORE) or labels & BLOCKING_LABELS:
        label = "CRITICAL" if "CRITICAL" in labels or (score or 0) >= 9.0 else "HIGH"
        return f"{label} (CVSS {score})" if score is not None else label, True
    shown = f"CVSS {score}" if score is not None else "/".join(sorted(labels & REPORT_LABELS) or sorted(labels))
    return shown, False


def _fixed_version(records: list[Json], package: Json) -> str:
    fixed: list[str] = []
    for record in records:
        for affected in record.get("affected", []):
            target = affected.get("package", {})
            if target.get("name") != package.get("name"):
                continue
            for rng in affected.get("ranges", []):
                fixed += [e["fixed"] for e in rng.get("events", []) if "fixed" in e]
    return ", ".join(sorted(set(fixed)))


def _relative(path: str, root: str | None) -> str:
    if root:
        try:
            return str(Path(path).relative_to(root))
        except ValueError:
            return path
    return path


def _names(group: Json, records: list[Json]) -> set[str]:
    """Every id and alias of a group, the group's and its records'."""
    names = set(group.get("ids", [])) | set(group.get("aliases", []))
    return names.union(*(set(r.get("aliases", [])) for r in records))


def _group_finding(group: Json, by_id: dict[str, Json], pkg: Json, lockfile: str) -> tuple[Finding, set[str]]:
    records = [by_id[i] for i in group.get("ids", []) if i in by_id]
    names = _names(group, records)
    severity, blocking = classify(group, records)
    p = pkg.get("package", {})
    ids = tuple(group.get("ids", [])) + tuple(a for a in sorted(names) if a not in group.get("ids", []))
    finding = Finding(
        ids, p.get("name", "?"), p.get("version", "?"), p.get("ecosystem", "?"),
        lockfile, severity, blocking, _fixed_version(records, p), None,
    )
    return finding, names


def _orphan_finding(record: Json, pkg: Json, lockfile: str) -> tuple[Finding, set[str]]:
    """#67: a vulnerability that no group lists is its own finding, classified from its own record alone."""
    names = {record["id"]} | set(record.get("aliases", []))
    severity, blocking = classify({}, [record])
    p = pkg.get("package", {})
    ids = (record["id"],) + tuple(a for a in sorted(names) if a != record["id"])
    finding = Finding(
        ids, p.get("name", "?"), p.get("version", "?"), p.get("ecosystem", "?"),
        lockfile, severity, blocking, _fixed_version([record], p), None,
    )
    return finding, names


def _findings(osv: Json, root: str | None) -> list[tuple[Finding, set[str]]]:
    out: list[tuple[Finding, set[str]]] = []
    for result in osv["results"]:
        lockfile = _relative(result.get("source", {}).get("path", "?"), root)
        for pkg in result.get("packages", []):
            by_id = {v["id"]: v for v in pkg.get("vulnerabilities", [])}
            groups = pkg.get("groups", [])
            out += [_group_finding(grp, by_id, pkg, lockfile) for grp in groups]
            grouped = {i for grp in groups for i in grp.get("ids", [])}
            out += [_orphan_finding(v, pkg, lockfile) for vid, v in by_id.items() if vid not in grouped]
    return out


def evaluate(osv: Json, exceptions: list[ExceptionEntry], today: date, root: str | None = None) -> Report:
    report = Report()
    report.ceiling = today + timedelta(days=MAX_REVIEW_DAYS)
    report.expired = [e for e in exceptions if e.review < today]
    report.beyond = [e for e in exceptions if e.review > report.ceiling]
    live = {e.vuln_id: e for e in exceptions if today <= e.review <= report.ceiling}
    used: set[str] = set()
    for finding, names in _findings(osv, root):
        match = next((live[n] for n in sorted(names) if n in live), None)
        if match:
            used.add(match.vuln_id)
            finding = replace(finding, excepted_by=match)
        report.findings.append(finding)
    report.unused = [e for e in live.values() if e.vuln_id not in used]
    return report


def render(report: Report) -> list[str]:
    lines: list[str] = []
    for f in sorted(report.findings, key=lambda x: (not x.blocking, x.lockfile, x.package, x.ids)):
        if f.excepted_by:
            status = f"excecao ate {f.excepted_by.review.isoformat()} ({f.excepted_by.reason})"
        else:
            status = "BLOQUEIA" if f.blocking else "aviso"
        fixed = f"; corrigido em {f.fixed}" if f.fixed else ""
        lines.append(
            f"{status}: {f.severity}: {' '.join(f.ids)}: {f.package} {f.version} ({f.ecosystem}) em {f.lockfile}{fixed}"
        )
    for e in report.expired:
        lines.append(
            f"BLOQUEIA: excecao vencida: {e.vuln_id} (revisao {e.review.isoformat()}, linha {e.line}): {e.reason}"
        )
    for e in report.beyond:
        lines.append(
            f"BLOQUEIA: excecao com revisao alem do limite: {e.vuln_id} (revisao {e.review.isoformat()}, linha {e.line}): "
            f"a data maxima permitida e {report.ceiling.isoformat() if report.ceiling else '?'} "
            f"(hoje + {MAX_REVIEW_DAYS} dias, UTC)"
        )
    for message in report.malformed:
        lines.append(f"BLOQUEIA: excecao malformada: {message}")
    for e in report.unused:
        lines.append(f"aviso: excecao sem uso: {e.vuln_id} (revisao {e.review.isoformat()}, linha {e.line})")
    blocking = sum(1 for f in report.findings if f.blocking and not f.excepted_by)
    lines.append(
        f"dependency-audit: {'FALHOU' if report.failed else 'passou'}: {blocking} achado(s) bloqueante(s), "
        f"{len(report.expired)} excecao(oes) vencida(s), {len(report.beyond)} excecao(oes) alem do limite, {len(report.malformed)} linha(s) malformada(s), "
        f"{len(report.findings)} achado(s) no total"
    )
    return lines


def private_names(osv: Json, prefixes: list[str]) -> list[str]:
    """#67: the exact names in an osv-scanner inventory that fall under a private prefix (`@barte/*` is `@barte/`)."""
    heads = tuple(p[:-1] for p in prefixes)
    names = {
        str(pkg.get("package", {}).get("name", ""))
        for result in osv["results"]
        for pkg in result.get("packages", [])
    }
    return sorted(n for n in names if n and n.startswith(heads))


def _expand_private(args: argparse.Namespace) -> int:
    """#67: prints the names of an inventory under the private prefixes; a tool error prints nothing and exits 2."""
    try:
        osv = json.loads(Path(args.results).read_text(encoding="utf-8")) if args.results else None
    except (OSError, ValueError) as error:
        print(f"dependency-audit: erro: tipo={type(error).__name__} entrada=inventory", file=sys.stderr)
        return 2
    problem = _shape_problem(osv) if osv is not None else "dependency-audit: erro: falta --results"
    if problem:
        print(problem, file=sys.stderr)
        return 2
    prefixes = [p for p in args.expand_private if p.endswith("*") and len(p) > 1]
    if len(prefixes) != len(args.expand_private):
        print("dependency-audit: erro: um prefixo privado termina em * e tem ao menos um caractere antes", file=sys.stderr)
        return 2
    for name in private_names(osv, prefixes):
        print(name)
    return 0


def _read_inputs(args: argparse.Namespace) -> tuple[date, Json, str] | None:
    failing = "today"  # #67: which input was being read, for the log; never the error's text
    try:
        today = date.fromisoformat(args.today) if args.today else datetime.now(timezone.utc).date()
        failing = "scanner"
        raw = Path(args.results).read_text(encoding="utf-8") if args.results else sys.stdin.read()
        osv = json.loads(raw)
        failing = "exceptions"
        text = Path(args.exceptions).read_text(encoding="utf-8") if args.exceptions else ""
    except (OSError, ValueError) as error:
        # #67: named fields only; the exception's text can carry a path or a fragment of the input.
        print(f"dependency-audit: erro: tipo={type(error).__name__} entrada={failing}", file=sys.stderr)
        return None
    return today, osv, text


def _shape_problem(osv: Json) -> str:
    """The error message when the scanner JSON lacks the shape `_findings` reads, else ''."""
    if not isinstance(osv, dict):
        return "dependency-audit: erro: o JSON do osv-scanner nao e um objeto"
    if not isinstance(osv.get("results"), list):
        return "dependency-audit: erro: o JSON do osv-scanner nao tem a lista results"
    return ""


def _report_problem(report: Report, scanner_exit: int) -> str:
    """The error message when osv-scanner reported findings the evaluator did not find, else ''."""
    if scanner_exit == 1 and not report.findings:
        return "dependency-audit: erro: o osv-scanner saiu 1 (achou vulnerabilidade) e o avaliador nao achou nenhuma"
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--results", help="osv-scanner JSON file; default: stdin")
    parser.add_argument("--exceptions", help="exceptions file; absent: no exceptions; given and missing: error")
    parser.add_argument("--today", help="AAAA-MM-DD; default: today in UTC (tests inject it)")
    parser.add_argument("--scanner-exit", type=int, default=0, help="osv-scanner's exit code; 1 with no finding is a tool error")
    parser.add_argument("--root", help="directory the lockfile paths are shown relative to")
    parser.add_argument("--expand-private", action="append", metavar="PREFIX",
                        help="with --results (an inventory): print the names under PREFIX*; repeatable")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exit_:
        return 2 if exit_.code else 0
    if args.expand_private:
        return _expand_private(args)
    inputs = _read_inputs(args)
    if inputs is None:
        return 2
    today, osv, text = inputs
    problem = _shape_problem(osv)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    exceptions, errors = parse_exceptions(text)
    report = evaluate(osv, exceptions, today, args.root)
    problem = _report_problem(report, args.scanner_exit)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    report.malformed = errors
    print("\n".join(render(report)))
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
