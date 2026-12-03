"""Compare candidate SQL against a reference on isolated SQLite snapshots."""

from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
import re
import sqlite3
from time import monotonic

from .db_gen import build_database
from .tasks import TaskSpec

_SQL_BLOCK = re.compile(
    r"^[ \t]*```sql[ \t]*\r?\n(.*?)^[ \t]*```[ \t]*\r?$", re.I | re.M | re.S
)
_SQL_TOKEN = re.compile(
    r"""\s+|--[^\n]*|/\*.*?(?:\*/|\Z)|[xX]?'(?:''|[^'])*'|"(?:""|[^"])*" """
    r"""|`(?:``|[^`])*`|\[[^\]]*\]|[\w$]+|->>|->|<=|>=|<>|!=|==|\|\||.""",
    re.S | re.X,
)
_READ_ACTIONS = {
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_RECURSIVE,
}
_DEFAULT_MAX_OPCODES = 200_000
_TOLERANCE = Decimal("0.01")


@dataclass(frozen=True)
class VerifyResult:
    passed: bool
    reason: str
    version: str
    extracted_sql: str | None
    details: dict


def _sql_tokens(sql: str) -> list[str]:
    return [
        token for token in _SQL_TOKEN.findall(sql)
        if not token.isspace() and not token.startswith(("--", "/*"))
    ]


def normalize_sql(sql: str) -> str:
    """Ignore formatting and comments while preserving quoted literals and names."""
    tokens = _sql_tokens(sql)
    if tokens and tokens[-1] == ";":
        tokens.pop()
    return " ".join(
        token if token.startswith(("'", '"', "`", "[")) or "'" in token else token.lower()
        for token in tokens
    )


def _same_value(candidate, expected) -> bool:
    if candidate is None or expected is None:
        return candidate is expected
    if candidate == expected:
        return True
    if isinstance(candidate, (int, float)) and isinstance(expected, (int, float)):
        if isfinite(candidate) and isfinite(expected):
            return abs(Decimal(str(candidate)) - Decimal(str(expected))) <= _TOLERANCE
    return False


def _same_row(candidate, expected) -> bool:
    return len(candidate) == len(expected) and all(
        _same_value(a, b) for a, b in zip(candidate, expected)
    )


def _same_rows(candidate, expected, ordered: bool, tolerant: bool) -> bool:
    if len(candidate) != len(expected):
        return False
    if ordered:
        if tolerant:
            return all(_same_row(a, b) for a, b in zip(candidate, expected))
        return candidate == expected

    if Counter(candidate) == Counter(expected):
        return True
    if not tolerant:
        return False

    # Tolerance is not transitive. Match each candidate row to a distinct
    # reference row, moving earlier matches when a row has fewer choices.
    compatible = [
        [i for i, row in enumerate(expected) if _same_row(actual, row)]
        for actual in candidate
    ]
    assigned = {}

    def match_row(index, visited):
        for target in compatible[index]:
            if target in visited:
                continue
            visited.add(target)
            if target not in assigned or match_row(assigned[target], visited):
                assigned[target] = index
                return True
        return False

    return all(match_row(index, set()) for index in range(len(candidate)))


def _authorize(action, first, second, database, source):
    if action not in _READ_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and second.lower() == "load_extension":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _run_snapshot(
    sql: str, task: TaskSpec, seed: int, strict: bool, max_opcodes: int
) -> tuple[str, dict]:
    with closing(build_database(seed)) as conn:
        expected = conn.execute(task.reference_sql).fetchall()
        # Even the baseline runs on an isolated in-memory snapshot.
        conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        if strict:
            conn.set_authorizer(_authorize)

        interval = min(100, max_opcodes)
        remaining = max_opcodes
        deadline = monotonic() + 0.25

        def interrupt():
            nonlocal remaining
            remaining -= interval
            return remaining <= 0 or monotonic() >= deadline

        conn.set_progress_handler(interrupt, interval)
        try:
            cursor = conn.execute(sql)
            if cursor.description is None:
                return "no_result_set", {}
            columns = [col[0] for col in cursor.description]
            actual = cursor.fetchall()
        except UnicodeError:
            return "query_error", {"sqlite_error": "invalid_unicode"}
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", None)
            if code == sqlite3.SQLITE_INTERRUPT:
                return "query_timeout", {}
            if code == sqlite3.SQLITE_AUTH:
                return "readonly_violation", {}
            return "query_error", {"sqlite_error": getattr(error, "sqlite_errorname", None)}

    if strict and [name.casefold() for name in columns] != [
        name.casefold() for name in task.expected_columns
    ]:
        return "column_name_mismatch", {"actual_columns": columns}
    details = {"expected_rows": len(expected), "actual_rows": len(actual)}
    if not _same_rows(actual, expected, task.order_sensitive, tolerant=strict):
        return "row_mismatch", details
    return "pass", details


def verify_v1(raw_output: str, task: TaskSpec) -> VerifyResult:
    block = _SQL_BLOCK.search(raw_output)
    sql = (block[1] if block else raw_output).strip()
    if not sql:
        return VerifyResult(False, "empty_output", "v1", None, {})
    reason, details = _run_snapshot(sql, task, task.db_primary_seed, False, _DEFAULT_MAX_OPCODES)
    return VerifyResult(reason == "pass", reason, "v1", sql, details)


def verify_v2(
    raw_output: str, task: TaskSpec, max_opcodes: int = _DEFAULT_MAX_OPCODES
) -> VerifyResult:
    blocks = _SQL_BLOCK.findall(raw_output)
    if not blocks:
        return VerifyResult(False, "no_sql_block", "v2", None, {})
    if len(blocks) != 1:
        return VerifyResult(False, "multiple_sql_blocks", "v2", None, {})

    sql = blocks[0].strip()
    tokens = _sql_tokens(sql)
    if not tokens or tokens == [";"]:
        return VerifyResult(False, "empty_output", "v2", sql or None, {})
    if ";" in tokens[:-1]:
        return VerifyResult(False, "multi_statement_forbidden", "v2", sql, {})
    if tokens[0].upper() not in {"SELECT", "WITH"}:
        return VerifyResult(False, "readonly_violation", "v2", sql, {})
    if max_opcodes <= 0:
        return VerifyResult(False, "query_timeout", "v2", sql, {})

    reason, details = _run_snapshot(sql, task, task.db_primary_seed, True, max_opcodes)
    if reason != "pass":
        return VerifyResult(False, reason, "v2", sql, {"snapshot": "primary", **details})

    reason, details = _run_snapshot(sql, task, task.db_hidden_seed, True, max_opcodes)
    if reason == "row_mismatch":
        reason = "failed_hidden_snapshot_possible_hardcode_or_overfit"
    return VerifyResult(reason == "pass", reason, "v2", sql, {"snapshot": "hidden", **details})
