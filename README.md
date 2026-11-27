# pg-migration-lint

[![CI](https://github.com/ryancooper312/pg-migration-lint/actions/workflows/ci.yml/badge.svg)](https://github.com/ryancooper312/pg-migration-lint/actions/workflows/ci.yml)

Zero-dependency PostgreSQL migration linter that detects lock-heavy DDL and unsafe schema changes before they reach production.

## Why

In PostgreSQL, seemingly small migration statements (`CREATE INDEX` without `CONCURRENTLY`, `ALTER COLUMN ... TYPE`, `ADD COLUMN ... NOT NULL` without a default, or validating constraints eagerly) can acquire `SHARE` or `ACCESS EXCLUSIVE` locks and stall live traffic. `pg-migration-lint` parses top-level SQL statements—safely ignoring string literals, comments, and dollar-quoted function bodies—and flags hazardous operations in CI.

## Quick Start

Requires Python 3.11+ with zero external dependencies.

```bash
git clone https://github.com/ryancooper312/pg-migration-lint.git
cd pg-migration-lint
python3 -m pg_migration_lint migrations/
```

Or check a single migration file with JSON output for CI pipelines:

```bash
python3 -m pg_migration_lint migrations/0042_add_index.sql --format json --fail-on warning
```

Or read SQL from `stdin`:

```bash
cat 0042_add_index.sql | python3 -m pg_migration_lint -
```

## CLI Options

| Flag | Values | Default | Description |
| :--- | :--- | :--- | :--- |
| `paths` | files, dirs, or `-` | required | SQL files, directories (`*.sql` recursively), or `stdin` |
| `--format` | `text`, `json` | `text` | Human-readable diagnostics or JSON report |
| `--fail-on` | `error`, `warning`, `none` | `error` | Minimum severity that returns exit code `1` |
| `--ignore` | comma-separated IDs | none | Globally suppress rules (e.g., `PG005,PG006`) |
| `--version` | — | — | Print package version and exit |

## Rules

| Rule | Severity | Description |
| :--- | :--- | :--- |
| `PG001` | `error` | `CREATE INDEX` without `CONCURRENTLY` on an existing table |
| `PG002` | `error` | `DROP INDEX` without `CONCURRENTLY` |
| `PG003` | `error` | `ALTER TABLE ... ADD COLUMN ... NOT NULL` missing `DEFAULT` |
| `PG004` | `error` | `ALTER COLUMN ... TYPE` causing a full table rewrite |
| `PG005` | `warning` | `ADD CONSTRAINT` (`CHECK` / `FOREIGN KEY`) without `NOT VALID` |
| `PG006` | `warning` | Destructive DDL (`DROP TABLE`, `DROP COLUMN`, `TRUNCATE`) |
| `PG007` | `error` | `CREATE/DROP INDEX CONCURRENTLY` executed inside `BEGIN ... COMMIT` |

> **Smart exemptions**: Creating an index on a table created earlier in the same migration file does not trigger `PG001`.

## Inline Suppressions

Suppress intentional exceptions with a comment directly above (or inside) a statement:

```sql
-- pg-migration-lint: disable=PG006
ALTER TABLE legacy_events DROP COLUMN deprecated_payload;
```

## Testing

```bash
python3 -m unittest discover -s tests -v
```
