"""Static lint rules for PostgreSQL DDL migrations."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal

from .parser import SqlStatement, split_statements

Severity = Literal["error", "warning"]


@dataclass(frozen=True, slots=True)
class RuleSpec:
    """Metadata describing a migration lint rule."""

    rule_id: str
    severity: Severity
    message: str
    suggestion: str


@dataclass(frozen=True, slots=True)
class Finding:
    """Single lint violation emitted for a SQL migration statement."""

    rule_id: str
    severity: Severity
    line: int
    message: str
    suggestion: str
    file_path: str = "<stdin>"

    def to_dict(self) -> dict[str, object]:
        """Convert the finding into a JSON-serializable dictionary."""
        return {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "file": self.file_path,
            "line": self.line,
            "message": self.message,
            "suggestion": self.suggestion,
        }


RULE_CATALOG: dict[str, RuleSpec] = {
    "PG001": RuleSpec(
        rule_id="PG001",
        severity="error",
        message="CREATE INDEX without CONCURRENTLY acquires a SHARE lock that blocks writes on existing tables.",
        suggestion="Use CREATE INDEX CONCURRENTLY (or CREATE UNIQUE INDEX CONCURRENTLY) outside a transaction.",
    ),
    "PG002": RuleSpec(
        rule_id="PG002",
        severity="error",
        message="DROP INDEX without CONCURRENTLY acquires an ACCESS EXCLUSIVE lock blocking reads and writes.",
        suggestion="Use DROP INDEX CONCURRENTLY outside a transaction.",
    ),
    "PG003": RuleSpec(
        rule_id="PG003",
        severity="error",
        message="ALTER TABLE ... ADD COLUMN ... NOT NULL without DEFAULT fails on non-empty tables or rewrites rows.",
        suggestion="Add the column as nullable (or with a constant DEFAULT), backfill in batches, then SET NOT NULL.",
    ),
    "PG004": RuleSpec(
        rule_id="PG004",
        severity="error",
        message="ALTER COLUMN ... TYPE rewrites the entire table under an ACCESS EXCLUSIVE lock.",
        suggestion="Add a new column, dual-write or backfill, swap columns, and drop the legacy column.",
    ),
    "PG005": RuleSpec(
        rule_id="PG005",
        severity="warning",
        message="ADD CONSTRAINT (CHECK / FOREIGN KEY) without NOT VALID scans the whole table under a lock.",
        suggestion="Add the constraint with NOT VALID first, then run ALTER TABLE ... VALIDATE CONSTRAINT separately.",
    ),
    "PG006": RuleSpec(
        rule_id="PG006",
        severity="warning",
        message="Destructive DDL (DROP TABLE, DROP COLUMN, or TRUNCATE) causes irreversible data loss if rolled back.",
        suggestion="Verify no active application queries depend on this object before dropping or truncating.",
    ),
    "PG007": RuleSpec(
        rule_id="PG007",
        severity="error",
        message="CREATE/DROP INDEX CONCURRENTLY cannot execute inside an explicit transaction block.",
        suggestion="Move CONCURRENTLY index operations into a separate non-transactional migration file.",
    ),
}

TX_BEGIN_RE = re.compile(r"^(?:BEGIN(?:\s+(?:WORK|TRANSACTION))?|START\s+TRANSACTION)\b", re.IGNORECASE)
TX_END_RE = re.compile(r"^(?:COMMIT|END(?:\s+(?:WORK|TRANSACTION))?|ROLLBACK)\b", re.IGNORECASE)
CREATE_TABLE_RE = re.compile(
    r"^CREATE\s+(?:(?:GLOBAL|LOCAL)\s+)?(?:TEMPORARY|TEMP|UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([^\s(]+)",
    re.IGNORECASE,
)
CREATE_INDEX_RE = re.compile(
    r"^CREATE\s+(UNIQUE\s+)?INDEX\b",
    re.IGNORECASE,
)
CREATE_INDEX_CONCURRENT_RE = re.compile(
    r"^CREATE\s+(?:UNIQUE\s+)?INDEX\s+CONCURRENTLY\b",
    re.IGNORECASE,
)
CREATE_INDEX_TABLE_RE = re.compile(
    r"\bON\s+(?:ONLY\s+)?([^\s(]+)",
    re.IGNORECASE,
)
DROP_INDEX_RE = re.compile(r"^DROP\s+INDEX\b", re.IGNORECASE)
DROP_INDEX_CONCURRENT_RE = re.compile(r"^DROP\s+INDEX\s+CONCURRENTLY\b", re.IGNORECASE)
ALTER_TABLE_RE = re.compile(r"^ALTER\s+TABLE\b", re.IGNORECASE)
ADD_COLUMN_CLAUSE_RE = re.compile(
    r"\bADD\s+(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(?![(\s]*CONSTRAINT\b)([^,]+)",
    re.IGNORECASE,
)
ALTER_TYPE_RE = re.compile(
    r"\bALTER\s+(?:COLUMN\s+)?(?:\"[^\"]+\"|\S+)\s+(?:SET\s+DATA\s+)?TYPE\b",
    re.IGNORECASE,
)
ADD_CONSTRAINT_RE = re.compile(
    r"\bADD\s+(?:CONSTRAINT\s+(?:\"[^\"]+\"|\S+)\s+)?(?:CHECK\s*\(|FOREIGN\s+KEY\b)",
    re.IGNORECASE,
)
DROP_TABLE_OR_TRUNCATE_RE = re.compile(r"^(?:DROP\s+TABLE\b|TRUNCATE\b)", re.IGNORECASE)
ALTER_DROP_COLUMN_RE = re.compile(
    r"\bDROP\s+(?:COLUMN\s+)?(?!CONSTRAINT\b|IF\s+EXISTS\s+CONSTRAINT\b)",
    re.IGNORECASE,
)


def _normalize_table_name(raw_name: str) -> str:
    cleaned = raw_name.strip().rstrip(";(")
    parts = [p.strip('"').lower() for p in cleaned.split(".") if p]
    return ".".join(parts)


def _table_aliases(raw_name: str) -> set[str]:
    norm = _normalize_table_name(raw_name)
    aliases = {norm}
    if "." in norm:
        aliases.add(norm.split(".")[-1])
    return aliases


def _make_finding(rule_id: str, line: int, file_path: str) -> Finding:
    spec = RULE_CATALOG[rule_id]
    return Finding(
        rule_id=spec.rule_id,
        severity=spec.severity,
        line=line,
        message=spec.message,
        suggestion=spec.suggestion,
        file_path=file_path,
    )


def _check_statement(
    stmt: SqlStatement,
    file_path: str,
    in_transaction: bool,
    created_tables: set[str],
) -> list[str]:
    sql = stmt.normalized
    triggered: list[str] = []

    if CREATE_INDEX_CONCURRENT_RE.match(sql) or DROP_INDEX_CONCURRENT_RE.match(sql):
        if in_transaction:
            triggered.append("PG007")
        return triggered

    if CREATE_INDEX_RE.match(sql):
        table_match = CREATE_INDEX_TABLE_RE.search(sql)
        target_table = _normalize_table_name(table_match.group(1)) if table_match else ""
        if not target_table or not (_table_aliases(target_table) & created_tables):
            triggered.append("PG001")
        return triggered

    if DROP_INDEX_RE.match(sql):
        triggered.append("PG002")
        return triggered

    if DROP_TABLE_OR_TRUNCATE_RE.match(sql):
        triggered.append("PG006")
        return triggered

    if ALTER_TABLE_RE.match(sql):
        for clause_match in ADD_COLUMN_CLAUSE_RE.finditer(sql):
            clause = clause_match.group(1)
            upper_clause = clause.upper()
            if (
                re.search(r"\bNOT\s+NULL\b", upper_clause)
                and not re.search(r"\bDEFAULT\b", upper_clause)
                and not re.search(r"\bGENERATED\s+(?:ALWAYS|BY\s+DEFAULT)\b", upper_clause)
            ):
                triggered.append("PG003")
                break

        if ALTER_TYPE_RE.search(sql):
            triggered.append("PG004")

        if ADD_CONSTRAINT_RE.search(sql) and not re.search(r"\bNOT\s+VALID\b", sql, re.IGNORECASE):
            triggered.append("PG005")

        # Distinguish DROP [COLUMN] from DROP CONSTRAINT to avoid false warnings.
        if re.search(r"\bDROP\s+COLUMN\b", sql, re.IGNORECASE) or (
            re.search(r"\bDROP\s+(?!CONSTRAINT\b|IF\s+EXISTS\s+CONSTRAINT\b)", sql, re.IGNORECASE)
            and not re.search(r"\bALTER\s+(?:COLUMN\s+)?(?:\"[^\"]+\"|\S+)\s+DROP\s+(?:DEFAULT|NOT\s+NULL|EXPRESSION|IDENTITY)\b", sql, re.IGNORECASE)
        ):
            triggered.append("PG006")

    return triggered


def lint_sql(
    sql: str,
    file_path: str = "<stdin>",
    ignore: Iterable[str] = (),
) -> list[Finding]:
    """Run all PostgreSQL migration safety checks on a SQL script string."""
    ignored_global = {code.strip().upper() for code in ignore if code.strip()}
    statements = split_statements(sql)
    findings: list[Finding] = []
    in_transaction = False
    created_tables: set[str] = set()

    for stmt in statements:
        norm = stmt.normalized
        if TX_BEGIN_RE.match(norm):
            in_transaction = True
            continue
        if TX_END_RE.match(norm):
            in_transaction = False
            continue

        create_table_match = CREATE_TABLE_RE.match(norm)
        if create_table_match:
            created_tables.update(_table_aliases(create_table_match.group(1)))

        rule_ids = _check_statement(stmt, file_path, in_transaction, created_tables)
        for rule_id in rule_ids:
            if rule_id in ignored_global or rule_id in stmt.disabled_rules:
                continue
            findings.append(_make_finding(rule_id, stmt.start_line, file_path))

    return findings


def lint_file(
    path: Path,
    ignore: Iterable[str] = (),
) -> list[Finding]:
    """Read a SQL migration file from disk and return all lint findings."""
    content = path.read_text(encoding="utf-8")
    return lint_sql(content, file_path=str(path), ignore=ignore)
