"""The web app's Agentic mode, on the tiny fake dataset. The tool-calling agent is replaced by a scripted run
(the LLM's tool calls and the tools' answers), so no API key, no MCP server process and no Docker are needed."""
import json

import pytest

pytest.importorskip("langchain_mcp_adapters")

from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage, ToolMessage  # noqa: E402

import agent.tool_agent  # noqa: E402
from agent.sql_tools import run_query  # noqa: E402
from data_engineering import select_subset  # noqa: E402
from data_engineering.processing import clean  # noqa: E402
from data_engineering.retrieval import index  # noqa: E402
from evaluation.datasets import build_eval_set  # noqa: E402
from webapp.server import create_app  # noqa: E402



def run_pipeline():
    select_subset.main()
    clean.main()
    build_eval_set.main()
    index.main()


class FakeLLM:                       # never called: the tool-calling run is scripted below
    def invoke(self, messages):
        raise AssertionError("not used in agentic mode")


def events(response):
    out = []
    for block in response.text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        out.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


GOOD_SQL = "SELECT frequency, COUNT(*) AS n FROM account GROUP BY frequency"


def scripted_run(question, db_id, llm=None):
    """What a real run looks like: find_tables -> a failing run_sql -> a fixed run_sql -> the answer."""
    async def run():
        yield AIMessage(content="", tool_calls=[{"name": "find_tables", "id": "c1",
                                                 "args": {"question": question, "db_id": db_id}}])
        yield ToolMessage(name="find_tables", tool_call_id="c1", content=json.dumps(
            {"table": "account", "source": "financial/database_description/account.csv", "score": 0.6, "via": "vector"}))
        yield AIMessage(content="", tool_calls=[{"name": "run_sql", "id": "c2",
                                                 "args": {"db_id": db_id, "sql": "SELECT nope FROM account"}}])
        yield ToolMessage(name="run_sql", tool_call_id="c2", content=json.dumps({"error": "SQLite error: no such column: nope"}))
        yield AIMessage(content="", tool_calls=[{"name": "run_sql", "id": "c3", "args": {"db_id": db_id, "sql": GOOD_SQL}}])
        columns, rows, truncated = run_query(db_id, GOOD_SQL)
        yield ToolMessage(name="run_sql", tool_call_id="c3",
                          content=json.dumps({"columns": columns, "rows": rows, "truncated": truncated}))
        yield AIMessage(content="There are two kinds of statements.\nSources: financial/database_description/account.csv")
    return run()


def test_agentic_mode_streams_each_tool_call_then_the_result(project, tmp_path, monkeypatch):
    run_pipeline()
    monkeypatch.setattr(agent.tool_agent, "stream_tool_agent", scripted_run)
    client = TestClient(create_app(llm=FakeLLM(), history_path=tmp_path / "h.db"))
    evts = events(client.get("/api/ask/stream", params={"question": "How many accounts per frequency?",
                                                         "db": "financial", "mode": "agentic"}))
    names = [name for name, _ in evts]
    assert names.count("tool_call") == 3 and names.count("tool_result") == 3 and names[-1] == "result"

    results = [e for n, e in evts if n == "tool_result"]
    assert [r["tool"] for r in results] == ["find_tables", "run_sql", "run_sql"]
    assert [r["ok"] for r in results] == [True, False, True]          # the failed query is shown, then fixed

    result = evts[-1][1]
    assert result["mode"] == "agentic" and result["status"] == "success"
    assert result["sql"] == GOOD_SQL and result["rows"] and result["attempts"] == 2
    assert result["answer"] == "There are two kinds of statements."    # the "Sources:" line is shown separately
    assert result["sources"] == ["financial/database_description/account.csv"]
    assert [c["tool"] for c in result["tool_calls"]] == ["find_tables", "run_sql", "run_sql"]
    assert result["failures"][0]["error"].startswith("SQLite error")
    assert client.get("/api/history").json()["items"][0]["status"] == "success"


def test_unknown_mode_is_refused(project, tmp_path):
    run_pipeline()
    client = TestClient(create_app(llm=FakeLLM(), history_path=tmp_path / "h.db"))
    assert client.get("/api/ask/stream", params={"question": "anything", "mode": "magic"}).status_code == 400
