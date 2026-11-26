"""Safe SQL tools: check that a query is one read-only SELECT, run it read-only, read the real DDL.

No LLM in this file, so it is easy to test.
"""
import re
import sqlite3
import time

import sqlglot
from sqlglot import expressions as exp

from data_engineering.config import database_path

MAX_ROWS = 200      # rows kept from a result
TIMEOUT_S = 10      # a query running longer is stopped

_QUERY_TYPES = (exp.Select, getattr(exp, "SetOperation", exp.Union))   # SELECT, UNION, INTERSECT, EXCEPT
_FORBIDDEN = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter)


class QueryError(Exception):
    """The query is not allowed or failed. The message is shown to the LLM so it can fix the SQL."""


def validate_sql(sql):
    """Return (ok, message). Only ONE read-only SELECT (with WITH / UNION allowed) is accepted."""
    if not sql or not sql.strip():
        return False, "The query is empty."
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except sqlglot.errors.SqlglotError as error:
        message = re.sub(r"\x1b\[[0-9;]*m", "", str(error))                # remove colour codes
        return False, f"SQL syntax error: {message}"
    if len(statements) != 1:
        return False, "Send exactly one SQL statement."
    root = statements[0]
    if not isinstance(root, _QUERY_TYPES) or root.find(*_FORBIDDEN):
        return False, "Only read-only SELECT queries are allowed."
    return True, ""


def _connect(db_id):
    conn = sqlite3.connect(f"file:{database_path(db_id).as_posix()}?mode=ro", uri=True)   # read-only
    conn.text_factory = lambda raw: raw.decode("utf-8", errors="replace")                  # BIRD has odd bytes
    return conn


def run_query(db_id, sql, max_rows=MAX_ROWS, timeout_s=TIMEOUT_S):
    """Run a SELECT. Returns (columns, rows, truncated). Raises QueryError with a readable message."""
    conn = _connect(db_id)
    deadline = time.monotonic() + timeout_s
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cursor = conn.execute(sql)
        columns = [c[0] for c in cursor.description or []]
        rows = cursor.fetchmany(max_rows + 1)
    except sqlite3.Error as error:
        if "interrupted" in str(error):
            raise QueryError(f"The query was stopped: it ran for more than {timeout_s} s (too slow).") from error
        raise QueryError(f"SQLite error: {error}") from error
    finally:
        conn.close()
    truncated = len(rows) > max_rows
    return columns, [list(r) for r in rows[:max_rows]], truncated


def get_ddl(db_id, tables):
    """The real CREATE TABLE statements (exact column names, types, foreign keys) of the given tables."""
    conn = _connect(db_id)
    try:
        found = dict((name.lower(), sql) for name, sql in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"))
    finally:
        conn.close()
    return "\n\n".join(found[t.lower()] for t in tables if t.lower() in found)


def get_samples(db_id, tables, rows=3, max_chars=30):
    """A few real rows of each table, so the LLM sees how values (dates, codes, ...) are really stored."""
    conn = _connect(db_id)
    parts = []
    try:
        for table in tables:
            quoted = table.replace('"', '""')
            try:
                cursor = conn.execute(f'SELECT * FROM "{quoted}" LIMIT {int(rows)}')
            except sqlite3.Error:
                continue
            lines = [f"{table}: " + " | ".join(c[0] for c in cursor.description)]
            for row in cursor.fetchall():
                lines.append("  " + " | ".join("NULL" if v is None else str(v)[:max_chars] for v in row))
            parts.append("\n".join(lines))
    finally:
        conn.close()
    return "\n\n".join(parts)
