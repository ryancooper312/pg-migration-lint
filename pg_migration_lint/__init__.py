"""Zero-dependency PostgreSQL migration linter for lock-heavy and unsafe DDL."""

from .rules import Finding, RULE_CATALOG, Severity, lint_file, lint_sql

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "Finding",
    "RULE_CATALOG",
    "Severity",
    "lint_file",
    "lint_sql",
]
