"""The application database: every question asked in the web app (SQLite file app_data/history.db).
It feeds the dashboard: recent questions, insights, domain distribution, success rate, response time."""
import json
import sqlite3
from pathlib import Path

DEFAULT_PATH = Path("app_data/history.db")
_SCHEMA = """CREATE TABLE IF NOT EXISTS queries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    question TEXT NOT NULL,
    selected TEXT NOT NULL,          -- what the user picked: 'all' or a database id
    db_id TEXT,                      -- the domain actually used
    confidence REAL,                 -- routing confidence when 'all' was picked
    status TEXT NOT NULL,            -- success | failed
    answer TEXT, sql TEXT, row_count INTEGER, attempts INTEGER, seconds REAL,
    tables TEXT                      -- JSON list of the tables given to the LLM
)"""


class History:
    def __init__(self, path=None):
        self.path = Path(path or DEFAULT_PATH)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute(_SCHEMA)
        return conn

    def add(self, record):
        conn = self._connect()
        try:
            cursor = conn.execute(
                "INSERT INTO queries (question, selected, db_id, confidence, status, answer, sql, row_count, "
                "attempts, seconds, tables) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (record["question"], record["selected"], record.get("db_id"), record.get("confidence"),
                 record["status"], record.get("answer"), record.get("sql"), record.get("row_count"),
                 record.get("attempts"), record.get("seconds"), json.dumps(record.get("tables") or [])))
            conn.commit()
            return cursor.lastrowid
        finally:
            conn.close()

    def recent(self, limit=20):
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM queries ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            return [{**dict(r), "tables": json.loads(r["tables"] or "[]")} for r in rows]
        finally:
            conn.close()

    def stats(self):
        conn = self._connect()
        try:
            total, ok, avg = conn.execute(
                "SELECT COUNT(*), SUM(status='success'), AVG(CASE WHEN status='success' THEN seconds END) "
                "FROM queries").fetchone()
            by_domain = {r["db_id"]: r["n"] for r in conn.execute(
                "SELECT db_id, COUNT(*) AS n FROM queries WHERE db_id IS NOT NULL GROUP BY db_id")}
            insights = [dict(r) for r in conn.execute(
                "SELECT id, created_at, question, db_id, answer FROM queries WHERE status='success' "
                "AND answer IS NOT NULL AND answer != '' ORDER BY id DESC LIMIT 5")]
        finally:
            conn.close()
        return {"total": total, "success_rate": round((ok or 0) / total, 3) if total else None,
                "avg_seconds": round(avg, 1) if avg else None, "by_domain": by_domain, "insights": insights}
