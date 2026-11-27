"""Comprehensive unit and CLI tests for pg-migration-lint."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from pg_migration_lint import Finding, RULE_CATALOG, lint_file, lint_sql
from pg_migration_lint.cli import main as cli_main


class TestMigrationLinter(unittest.TestCase):
    """Covers SQL tokenizer edge cases, all seven rules, and CLI exit behavior."""

    def test_pg001_create_index_requires_concurrently_except_new_tables(self) -> None:
        sql = """
        CREATE TABLE public.invoices (
            id bigserial PRIMARY KEY,
            account_id bigint NOT NULL
        );
        CREATE INDEX idx_invoices_account ON public.invoices (account_id);
        CREATE INDEX idx_users_email ON users (email);
        CREATE UNIQUE INDEX CONCURRENTLY idx_users_handle ON users (handle);
        """
        findings = lint_sql(sql, file_path="001_init.sql")
        self.assertEqual([f.rule_id for f in findings], ["PG001"])
        self.assertEqual(findings[0].line, 7)
        self.assertEqual(findings[0].severity, "error")

    def test_pg002_drop_index_requires_concurrently(self) -> None:
        sql = """
        DROP INDEX IF EXISTS idx_old_orders;
        DROP INDEX CONCURRENTLY IF EXISTS idx_new_orders;
        """
        findings = lint_sql(sql)
        self.assertEqual([f.rule_id for f in findings], ["PG002"])
        self.assertEqual(findings[0].line, 2)

    def test_pg003_add_not_null_column_requires_default_or_generated(self) -> None:
        sql = """
        ALTER TABLE orders ADD COLUMN status text NOT NULL;
        ALTER TABLE orders ADD COLUMN created_source text NOT NULL DEFAULT 'web';
        ALTER TABLE orders ADD COLUMN legacy_ref text;
        ALTER TABLE orders ADD COLUMN org_key bigint GENERATED ALWAYS AS (id * 2) STORED NOT NULL;
        """
        findings = lint_sql(sql)
        self.assertEqual([f.rule_id for f in findings], ["PG003"])
        self.assertEqual(findings[0].line, 2)

    def test_pg004_alter_column_type_rewrites_table(self) -> None:
        sql = """
        ALTER TABLE accounts ALTER COLUMN balance TYPE numeric(18, 2);
        ALTER TABLE accounts ALTER COLUMN label SET DATA TYPE text;
        ALTER TABLE accounts ALTER COLUMN nickname SET DEFAULT 'anon';
        """
        findings = lint_sql(sql)
        self.assertEqual([f.rule_id for f in findings], ["PG004", "PG004"])
        self.assertEqual([f.line for f in findings], [2, 3])

    def test_pg005_constraints_recommend_not_valid(self) -> None:
        sql = """
        ALTER TABLE items ADD CONSTRAINT chk_positive CHECK (qty > 0);
        ALTER TABLE items ADD CONSTRAINT fk_order FOREIGN KEY (order_id) REFERENCES orders(id) NOT VALID;
        ALTER TABLE items VALIDATE CONSTRAINT fk_order;
        """
        findings = lint_sql(sql)
        self.assertEqual([f.rule_id for f in findings], ["PG005"])
        self.assertEqual(findings[0].severity, "warning")

    def test_pg006_destructive_ddl_without_false_positive_on_drop_default(self) -> None:
        sql = """
        DROP TABLE legacy_logs;
        TRUNCATE TABLE temp_events;
        ALTER TABLE users DROP COLUMN obsolete_flag;
        ALTER TABLE users DROP CONSTRAINT IF EXISTS chk_legacy;
        ALTER TABLE users ALTER COLUMN bio DROP NOT NULL;
        ALTER TABLE users ALTER COLUMN bio DROP DEFAULT;
        """
        findings = lint_sql(sql)
        self.assertEqual([f.rule_id for f in findings], ["PG006", "PG006", "PG006"])
        self.assertEqual([f.line for f in findings], [2, 3, 4])

    def test_pg007_concurrent_index_inside_transaction_fails(self) -> None:
        sql = """
        BEGIN;
        CREATE INDEX CONCURRENTLY idx_events_ts ON events (created_at);
        DROP INDEX CONCURRENTLY idx_events_old;
        COMMIT;
        CREATE INDEX CONCURRENTLY idx_events_kind ON events (kind);
        """
        findings = lint_sql(sql)
        self.assertEqual([f.rule_id for f in findings], ["PG007", "PG007"])
        self.assertEqual([f.line for f in findings], [3, 4])

    def test_tokenizer_ignores_literals_dollar_blocks_and_nested_comments(self) -> None:
        sql = """
        /* outer comment /* nested ALTER TABLE users DROP COLUMN x; */ DROP TABLE users; */
        INSERT INTO audit_log (note) VALUES ('DROP TABLE accounts; CREATE INDEX idx_fake ON t(a);');
        CREATE FUNCTION notify_event() RETURNS trigger AS $fn$
        BEGIN
            -- Inside dollar-quoted PL/pgSQL function body
            TRUNCATE audit_staging;
            RETURN NEW;
        END;
        $fn$ LANGUAGE plpgsql;
        """
        self.assertEqual(lint_sql(sql), [])

    def test_inline_disable_directives_and_global_ignore(self) -> None:
        sql = """
        -- pg-migration-lint: disable=PG001
        CREATE INDEX idx_sessions_token ON sessions (token);
        -- pg-migration-lint: disable=PG006
        ALTER TABLE sessions DROP COLUMN old_col, ALTER COLUMN user_id TYPE bigint;
        """
        findings = lint_sql(sql)
        self.assertEqual([f.rule_id for f in findings], ["PG004"])
        self.assertEqual(lint_sql(sql, ignore=["pg004"]), [])

    def test_rule_catalog_covers_all_seven_rules(self) -> None:
        self.assertEqual(sorted(RULE_CATALOG), [f"PG00{i}" for i in range(1, 8)])
        sample = Finding("PG001", "error", 1, "msg", "hint", "001.sql")
        self.assertEqual(sample.to_dict()["file"], "001.sql")

    def test_cli_json_format_fail_on_thresholds_and_directory_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mig_dir = Path(tmp) / "migrations"
            mig_dir.mkdir()
            (mig_dir / "001_warn.sql").write_text(
                "ALTER TABLE users ADD CONSTRAINT chk_age CHECK (age >= 0);\n",
                encoding="utf-8",
            )
            (mig_dir / "002_ok.sql").write_text(
                "CREATE INDEX CONCURRENTLY idx_users_org ON users (org_id);\n",
                encoding="utf-8",
            )

            self.assertEqual(len(lint_file(mig_dir / "001_warn.sql")), 1)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_default = cli_main([str(mig_dir), "--format", "json"])
            self.assertEqual(rc_default, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["summary"]["files_checked"], 2)
            self.assertEqual(payload["summary"]["warnings"], 1)
            self.assertEqual(payload["findings"][0]["rule_id"], "PG005")

            buf_warn = io.StringIO()
            with redirect_stdout(buf_warn):
                rc_warn = cli_main([str(mig_dir), "--fail-on", "warning"])
            self.assertEqual(rc_warn, 1)

            buf_none = io.StringIO()
            with redirect_stdout(buf_none):
                rc_ignored = cli_main([str(mig_dir), "--ignore", "PG005", "--fail-on", "warning"])
            self.assertEqual(rc_ignored, 0)

    def test_cli_missing_path_returns_exit_code_2(self) -> None:
        rc = cli_main(["/nonexistent/path/999_missing.sql"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
