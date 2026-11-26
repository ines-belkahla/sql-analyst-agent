"""The agent on the tiny fake dataset, with a scripted fake LLM (no API key, no Docker, no internet)."""
from types import SimpleNamespace

import pytest

from agent import trace
from agent.graph import extract_sql, run_agent
from agent.sql_tools import QueryError, get_ddl, get_samples, run_query, validate_sql
from data_engineering import select_subset
from data_engineering.processing import clean
from data_engineering.retrieval import index
from evaluation.datasets import build_eval_set


def run_pipeline():
    select_subset.main()
    clean.main()
    build_eval_set.main()
    index.main()


class FakeLLM:
    """Replies with the scripted texts, one per call, and remembers the messages it received."""
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def invoke(self, messages):
        self.calls.append(messages)
        return SimpleNamespace(content=self.replies.pop(0))


@pytest.mark.parametrize("sql, ok", [
    ("SELECT 1", True),
    ("WITH a AS (SELECT 1 AS x) SELECT x FROM a", True),
    ("SELECT 1 UNION SELECT 2", True),
    ("SELECT 1; DROP TABLE account", False),      # two statements
    ("DROP TABLE account", False),
    ("DELETE FROM account", False),
    ("PRAGMA table_info(account)", False),
    ("ATTACH DATABASE 'x.db' AS x", False),
    ("WITH d AS (DELETE FROM account) SELECT 1", False),
    ("SELEC oops FROM", False),
    ("", False),
])
def test_validate_sql(sql, ok):
    assert validate_sql(sql)[0] is ok


def test_extract_sql():
    assert extract_sql("```sql\nSELECT 1;\n```") == "SELECT 1"
    assert extract_sql("SELECT 2") == "SELECT 2"


def test_run_query_limits_and_ddl(project):
    run_pipeline()
    columns, rows, truncated = run_query("financial", "SELECT * FROM account", max_rows=1)
    assert columns == ["account_id", "frequency", "date"] and len(rows) == 1 and truncated
    with pytest.raises(QueryError, match="too slow"):
        run_query("financial", "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c",
                  timeout_s=0.3)
    with pytest.raises(QueryError, match="SQLite error"):
        run_query("financial", "SELECT nope FROM account")
    with pytest.raises(QueryError):                      # the connection is read-only, even without validation
        run_query("financial", "DELETE FROM account")
    assert "REFERENCES account" in get_ddl("financial", ["loan", "account"])


def test_agent_answers(project):
    run_pipeline()
    llm = FakeLLM(["```sql\nSELECT COUNT(*) FROM account WHERE frequency = 'POPLATEK MESICNE'\n```",
                   "One account gets a monthly statement."])
    result = run_agent("How many accounts get a monthly statement?", "financial", llm=llm)
    assert result["rows"] == [[1]] and result["attempts"] == 1 and result["error"] == ""
    assert result["answer"] == "One account gets a monthly statement."
    assert result["sources"] == ["financial/database_description/account.csv"]   # only the table the SQL uses
    assert len(llm.calls) == 2


def test_agent_repairs_a_wrong_query(project):
    run_pipeline()
    llm = FakeLLM(["SELECT nope FROM account", "SELECT COUNT(*) FROM account", "There are two accounts."])
    result = run_agent("How many accounts are there?", "financial", llm=llm)
    assert result["attempts"] == 2 and result["rows"] == [[2]] and result["error"] == ""
    assert len(result["failures"]) == 1
    assert "no such column" in llm.calls[1][-1][1]       # the 2nd prompt shows the error to the LLM


def test_agent_refuses_to_modify_data(project):
    run_pipeline()
    llm = FakeLLM(["DROP TABLE account"] * 3)
    result = run_agent("Delete everything", "financial", llm=llm)
    assert result["attempts"] == 3 and result["error"] and result["answer"].startswith("I could not")
    assert len(llm.calls) == 3                           # no answer call when it failed
    assert run_query("financial", "SELECT COUNT(*) FROM account")[1] == [[2]]   # data untouched


def test_trace_shows_every_step(project, capsys):
    run_pipeline()
    llm = FakeLLM(["SELECT nope FROM account", "SELECT COUNT(*) FROM account", "Two accounts."])
    trace.main(["How many accounts are there?", "--db", "financial"], llm=llm)
    out = capsys.readouterr().out
    for expected in ["GRAPH (Mermaid)", "generate_sql", "ERROR: SQLite error", "attempt 2", "1 row(s)", "Two accounts."]:
        assert expected in out
    assert out.index("retrieve") < out.index("generate_sql") < out.index("answer")


def test_samples_are_given_to_the_llm(project):
    run_pipeline()
    samples = get_samples("financial", ["account", "no_such_table"], rows=2)
    assert samples.startswith("account: account_id | frequency | date") and "POPLATEK" in samples
    llm = FakeLLM(["SELECT COUNT(*) FROM account", "Two accounts."])
    run_agent("How many accounts are there?", "financial", llm=llm)
    prompt = llm.calls[0][-1][1]
    assert "## Sample rows (real values)" in prompt and "POPLATEK" in prompt
