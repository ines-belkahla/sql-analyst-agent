"""The Streamlit page runs and shows an answer (the agent is replaced by a canned result)."""
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[2] / "streamlit_app.py"
RESULT = {"question": "How many accounts get a monthly statement?", "db_id": "financial",
          "sql": "SELECT COUNT(*) FROM account", "columns": ["COUNT(*)"], "rows": [[4167]], "truncated": False,
          "answer": "There are 4,167 accounts with a monthly statement.", "sources": ["financial/account.csv"],
          "tables": ["account", "loan"], "attempts": 2, "error": "",
          "failures": [{"sql": "SELECT nope", "error": "SQLite error: no such column: nope"}],
          "retrieved": [{"table": "account", "via": "vector", "vector_score": 0.51},
                        {"table": "loan", "via": "fk", "vector_score": None}]}


def test_app_shows_the_answer(monkeypatch):
    calls = []

    def fake_run_agent(question, db_id, evidence="", llm=None, retrieval=None, explain=True):
        calls.append((question, db_id, retrieval))
        return RESULT

    monkeypatch.setattr("agent.graph.run_agent", fake_run_agent)
    monkeypatch.setattr("agent.llm.get_llm", lambda: object())
    at = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not at.exception
    assert at.button[0].disabled                                            # nothing to ask yet
    at.text_area[0].set_value("How many accounts get a monthly statement?").run()
    at.button[0].click().run()
    assert not at.exception
    assert calls and calls[0][2] == {"k": 3, "expand_fk": True}             # the recommended setting by default
    text = " ".join(m.value for m in at.markdown)
    assert "4,167 accounts" in text and "added: linked by a foreign key" in text
    assert any(code.value == "SELECT COUNT(*) FROM account" for code in at.code)
