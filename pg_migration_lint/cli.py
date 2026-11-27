"""Command-line interface for pg-migration-lint."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from . import __version__
from .rules import Finding, lint_file, lint_sql


def _collect_sql_targets(targets: Sequence[str]) -> tuple[list[Path], bool, list[str]]:
    files: list[Path] = []
    read_stdin = False
    errors: list[str] = []
    seen: set[Path] = set()

    for raw in targets:
        if raw == "-":
            read_stdin = True
            continue
        p = Path(raw)
        if not p.exists():
            errors.append(f"Path not found: {raw}")
            continue
        if p.is_dir():
            for sql_file in sorted(p.rglob("*.sql")):
                resolved = sql_file.resolve()
                if sql_file.is_file() and resolved not in seen:
                    seen.add(resolved)
                    files.append(sql_file)
        elif p.is_file():
            resolved = p.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(p)
        else:
            errors.append(f"Unsupported path type: {raw}")

    return files, read_stdin, errors


def _should_fail(findings: Sequence[Finding], fail_on: str) -> bool:
    if fail_on == "none":
        return False
    if fail_on == "warning":
        return len(findings) > 0
    return any(f.severity == "error" for f in findings)


def _format_text(findings: Sequence[Finding], file_count: int) -> str:
    lines = [
        f"{f.file_path}:{f.line}: [{f.severity}] {f.rule_id}: {f.message} (hint: {f.suggestion})"
        for f in findings
    ]
    errors = sum(1 for f in findings if f.severity == "error")
    warnings = sum(1 for f in findings if f.severity == "warning")
    lines.append(
        f"Checked {file_count} migration source(s): {errors} error(s), {warnings} warning(s)."
    )
    return "\n".join(lines)


def _format_json(findings: Sequence[Finding], file_count: int) -> str:
    errors = sum(1 for f in findings if f.severity == "error")
    warnings = sum(1 for f in findings if f.severity == "warning")
    payload = {
        "summary": {
            "files_checked": file_count,
            "errors": errors,
            "warnings": warnings,
        },
        "findings": [f.to_dict() for f in findings],
    }
    return json.dumps(payload, indent=2)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for linting PostgreSQL migration files."""
    parser = argparse.ArgumentParser(
        prog="pg-migration-lint",
        description="Static safety linter for PostgreSQL SQL migrations.",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="SQL migration files, directories (scanned recursively for *.sql), or '-' for stdin.",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    parser.add_argument(
        "--fail-on",
        choices=("error", "warning", "none"),
        default="error",
        help="Minimum finding severity that causes a non-zero exit code (default: error).",
    )
    parser.add_argument(
        "--ignore",
        default="",
        help="Comma-separated list of rule IDs to ignore globally (e.g. PG005,PG006).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.paths:
        parser.print_help(sys.stderr)
        return 2

    files, read_stdin, errors = _collect_sql_targets(args.paths)
    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 2

    ignored = [code.strip() for code in args.ignore.split(",") if code.strip()]
    findings: list[Finding] = []
    sources_checked = 0

    for sql_file in files:
        sources_checked += 1
        findings.extend(lint_file(sql_file, ignore=ignored))

    if read_stdin:
        sources_checked += 1
        findings.extend(lint_sql(sys.stdin.read(), file_path="<stdin>", ignore=ignored))

    if args.format == "json":
        print(_format_json(findings, sources_checked))
    else:
        print(_format_text(findings, sources_checked))

    return 1 if _should_fail(findings, args.fail_on) else 0
