"""MCP server: the SQL analyst's tools, usable by any MCP client
(the MCP Inspector, Claude Desktop, or our own tool-calling agent).

    python mcp_server.py          # starts the server (stdio)
    npx @modelcontextprotocol/inspector vtest/Scripts/python.exe mcp_server.py   # try the tools in a browser

Debug messages go to mcp_server.log (an MCP server must keep stdout/stderr quiet).
"""
import os
import sys

# ---- keep the server quiet: progress bars and warnings can block the stdio pipe (seen on Windows) ----
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
_LOG = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.log"), "a", buffering=1, encoding="utf-8")
os.dup2(_LOG.fileno(), 2)          # everything written to stderr (Python or C code) goes to the log file
sys.stderr = _LOG

from mcp.server.fastmcp import FastMCP  # noqa: E402  (imports after the setup above, on purpose)

from agent.graph import run_agent  # noqa: E402
from agent.sql_tools import QueryError, get_ddl, get_samples, run_query, validate_sql  # noqa: E402
from data_engineering.data_api import (get_embeddings, get_table_documents,  # noqa: E402
                                       list_databases, search_schema)

mcp = FastMCP("sql-analyst")


@mcp.tool()
def databases() -> list[str]:
    """List the databases that can be queried."""
    return list_databases()


@mcp.tool()
def find_tables(question: str, db_id: str, k: int = 3) -> list[dict]:
    """RAG search: the tables of `db_id` most relevant to `question`,
    plus the tables that link them (foreign keys). Each result has its source file (citation)."""
    hits = search_schema(question, db_id, k=k, expand_fk=True)
    return [{"table": h["table"], "source": h["source"], "score": h["vector_score"],
             "via": h.get("via", "vector"), "description": h["text"]} for h in hits]


@mcp.tool()
def table_ddl(db_id: str, tables: list[str] | None = None) -> str:
    """The real CREATE TABLE statements and 3 sample rows of the given tables
    (all tables if none are given). Use it before writing SQL."""
    names = tables or [d["table"] for d in get_table_documents(db_id).values()]
    return get_ddl(db_id, names) + "\n\n-- Sample rows\n" + get_samples(db_id, names)


@mcp.tool()
def run_sql(db_id: str, sql: str) -> dict:
    """Run ONE read-only SELECT on `db_id`. It is checked first, runs read-only,
    returns at most 200 rows and stops after 10 seconds. On a problem, returns {"error": ...}."""
    ok, message = validate_sql(sql)
    if not ok:
        return {"error": message}
    try:
        columns, rows, truncated = run_query(db_id, sql)
    except QueryError as error:
        return {"error": str(error)}
    return {"columns": columns, "rows": rows, "truncated": truncated}


@mcp.tool()
def ask(question: str, db_id: str) -> dict:
    """The complete fixed-pipeline agent: question -> tables -> SQL -> result -> answer with sources."""
    r = run_agent(question, db_id)
    return {k: r[k] for k in ("answer", "sql", "columns", "rows", "sources", "attempts", "error")}


def warm_up():
    """Load the embedding model once at start-up, so the first find_tables call is fast."""
    try:
        get_embeddings().embed_query("warm up")
        print("embedding model loaded", file=sys.stderr)
    except Exception as error:                      # the server still starts; find_tables will report the error
        print(f"warm-up failed: {error!r}", file=sys.stderr)


if __name__ == "__main__":
    warm_up()
    mcp.run()          # stdio transport: the client starts this script and talks to it