"""PostgreSQL SQL tokenizer and statement splitter with comment directive support."""

from __future__ import annotations

from dataclasses import dataclass
import re

DIRECTIVE_RE = re.compile(
    r"pg-migration-lint\s*:\s*disable\s*=\s*([A-Za-z0-9_,\s-]+)",
    re.IGNORECASE,
)
DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")


@dataclass(frozen=True, slots=True)
class SqlStatement:
    """Represents one parsed top-level SQL statement and its metadata."""

    raw: str
    normalized: str
    start_line: int
    end_line: int
    disabled_rules: frozenset[str]


def _extract_directives(comment_text: str) -> set[str]:
    disabled: set[str] = set()
    for match in DIRECTIVE_RE.finditer(comment_text):
        for token in match.group(1).split(","):
            code = token.strip().upper()
            if code:
                disabled.add(code)
    return disabled


def split_statements(sql: str) -> list[SqlStatement]:
    """Split SQL text into top-level statements while preserving line numbers.

    Strings, dollar-quoted blocks, double-quoted identifiers, line comments, and
    nested block comments are handled so semicolons or keywords inside literals
    or PL/pgSQL bodies never trigger false positives.
    """
    statements: list[SqlStatement] = []
    n = len(sql)
    i = 0
    line = 1

    raw_buf: list[str] = []
    norm_buf: list[str] = []
    stmt_start_line: int | None = None
    pending_disabled: set[str] = set()

    def _mark_token_start(current_line: int) -> None:
        nonlocal stmt_start_line
        if stmt_start_line is None:
            stmt_start_line = current_line

    def _flush_statement(end_line: int) -> None:
        nonlocal stmt_start_line, pending_disabled
        raw_text = "".join(raw_buf).strip()
        norm_text = " ".join("".join(norm_buf).split())
        if raw_text and norm_text:
            statements.append(
                SqlStatement(
                    raw=raw_text,
                    normalized=norm_text,
                    start_line=stmt_start_line or end_line,
                    end_line=end_line,
                    disabled_rules=frozenset(pending_disabled),
                )
            )
        raw_buf.clear()
        norm_buf.clear()
        stmt_start_line = None
        pending_disabled = set()

    while i < n:
        ch = sql[i]

        # Line comment: -- ...
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            end = sql.find("\n", i + 2)
            if end == -1:
                comment_body = sql[i + 2 :]
                raw_buf.append(sql[i:])
                pending_disabled.update(_extract_directives(comment_body))
                i = n
            else:
                comment_body = sql[i + 2 : end]
                raw_buf.append(sql[i : end + 1])
                norm_buf.append(" ")
                pending_disabled.update(_extract_directives(comment_body))
                line += 1
                i = end + 1
            continue

        # Nested block comment: /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            depth = 1
            start = i
            i += 2
            comment_chars: list[str] = []
            while i < n and depth > 0:
                if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
                    depth += 1
                    comment_chars.append("/*")
                    i += 2
                elif sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    depth -= 1
                    if depth > 0:
                        comment_chars.append("*/")
                    i += 2
                else:
                    if sql[i] == "\n":
                        line += 1
                    comment_chars.append(sql[i])
                    i += 1
            raw_buf.append(sql[start:i])
            norm_buf.append(" ")
            pending_disabled.update(_extract_directives("".join(comment_chars)))
            continue

        # Dollar-quoted block: $$...$$ or $tag$...$tag$
        if ch == "$":
            tag_match = DOLLAR_TAG_RE.match(sql, i)
            if tag_match:
                tag = tag_match.group(0)
                _mark_token_start(line)
                close_pos = sql.find(tag, tag_match.end())
                if close_pos == -1:
                    chunk = sql[i:]
                    line += chunk.count("\n")
                    raw_buf.append(chunk)
                    norm_buf.append(" $$ ")
                    i = n
                else:
                    end_pos = close_pos + len(tag)
                    chunk = sql[i:end_pos]
                    line += chunk.count("\n")
                    raw_buf.append(chunk)
                    norm_buf.append(" $$ ")
                    i = end_pos
                continue

        # Single-quoted string literal: '...' (with '' escaping)
        if ch == "'":
            _mark_token_start(line)
            start = i
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                if sql[i] == "\n":
                    line += 1
                i += 1
            raw_buf.append(sql[start:i])
            norm_buf.append(" '' ")
            continue

        # Double-quoted identifier: "..." (with "" escaping)
        if ch == '"':
            _mark_token_start(line)
            start = i
            i += 1
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                if sql[i] == "\n":
                    line += 1
                i += 1
            ident = sql[start:i]
            raw_buf.append(ident)
            norm_buf.append(ident)
            continue

        if ch == ";":
            raw_buf.append(ch)
            _flush_statement(line)
            i += 1
            continue

        if ch == "\n":
            raw_buf.append(ch)
            norm_buf.append(" ")
            line += 1
            i += 1
            continue

        if not ch.isspace():
            _mark_token_start(line)

        raw_buf.append(ch)
        norm_buf.append(ch)
        i += 1

    _flush_statement(line)
    return statements
