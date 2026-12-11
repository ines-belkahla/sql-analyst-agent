"""The web backend on the tiny fake dataset, with a scripted fake LLM (no API key, no Docker, no internet)."""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from data_engineering import select_subset
from data_engineering.processing import clean
from data_engineering.retrieval import index
from evaluation.datasets import build_eval_set
from webapp import insights
from webapp.history import History
from webapp.server import create_app


def run_pipeline():
    select_subset.main()
    clean.main()
    build_eval_set.main()
    index.main()


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def invoke(self, messages):
        return SimpleNamespace(content=self.replies.pop(0))


def events(response):
    out = []
    for block in response.text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        out.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


def stage_ids(evts, status):
    return [e["id"] for name, e in evts if name == "stage" and e["status"] == status]


# ---------- result profile (no server needed) ----------
def test_profile_single_row_gives_kpi_cards():
    p = insights.profile_result(["total_loans", "avg_amount"], [[12, 5300.5]])
    assert [k["value"] for k in p["kpis"]] == [12, 5300.5] and p["chart"]["type"] == "none"


def test_profile_ranking_gives_a_bar_chart_with_highest_kpi():
    p = insights.profile_result(["driver", "wins"], [["Hamilton", 103], ["Schumacher", 91], ["Vettel", 53]])
    assert p["chart"]["type"] == "bar" and p["chart"]["labels"][0] == "Hamilton"
    assert any(k["label"] == "Highest wins" and k["hint"] == "Hamilton" for k in p["kpis"])


def test_profile_years_give_a_line_chart_and_ids_are_not_metrics():
    p = insights.profile_result(["year", "races", "circuit_id"], [[2007, 17, 1], [2008, 18, 2], [2009, 17, 3]])
    assert p["chart"]["type"] == "line" and [s["name"] for s in p["chart"]["series"]] == ["races"]


def test_profile_empty_result():
    assert insights.profile_result(["x"], [])["kpis"] == [] and insights.profile_result(["x"], [])["chart"]["type"] == "none"


def test_history_database(tmp_path):
    history = History(tmp_path / "h.db")
    assert history.stats()["total"] == 0
    history.add({"question": "q1", "selected": "all", "db_id": "financial", "status": "success", "answer": "a",
                 "seconds": 2.0, "tables": ["account"]})
    history.add({"question": "q2", "selected": "financial", "db_id": "financial", "status": "failed"})
    stats = history.stats()
    assert stats["total"] == 2 and stats["success_rate"] == 0.5 and stats["by_domain"] == {"financial": 2}
    assert history.recent(1)[0]["question"] == "q2" and stats["insights"][0]["answer"] == "a"


# ---------- the API ----------
def test_schema_health_and_unknown_database(project, tmp_path):
    run_pipeline()
    client = TestClient(create_app(llm=FakeLLM([]), history_path=tmp_path / "h.db"))
    schema = client.get("/api/schema/financial").json()
    names = {t["name"]: t for t in schema["tables"]}
    assert {"account", "loan"} <= set(names) and names["account"]["columns"][0]["name"] == "account_id"
    assert {"from_table": "loan", "from_column": "account_id", "to_table": "account",
            "to_column": "account_id"} in schema["relationships"]
    assert client.get("/api/schema/nope").status_code == 404
    health = client.get("/api/health").json()
    assert health["qdrant"]["ok"] and health["qdrant"]["points"] > 0
    financial = next(d for d in health["databases"] if d["id"] == "financial")
    assert financial["ok"] and financial["tables"] >= 2 and financial["documents"] > 0 and financial["label"] == "Finance"
    assert client.get("/").status_code == 200 and client.get("/static/index.html").status_code == 200


def test_ask_streams_the_stages_then_the_result(project, tmp_path):
    run_pipeline()
    llm = FakeLLM(["SELECT frequency, COUNT(*) AS n FROM account GROUP BY frequency", "Two kinds of statements."])
    client = TestClient(create_app(llm=llm, history_path=tmp_path / "h.db"))
    evts = events(client.get("/api/ask/stream", params={"question": "How many accounts per frequency?",
                                                         "db": "financial"}))
    assert stage_ids(evts, "done") == [1, 2, 3, 4, 5, 6, 7, 8]
    names = [name for name, _ in evts]
    assert names[-1] == "result" and names.index("result") == len(names) - 1
    result = evts[-1][1]
    assert result["status"] == "success" and result["domain"]["label"] == "Finance"
    assert result["domain"]["mode"] == "selected" and result["answer"] == "Two kinds of statements."
    assert result["chart"]["type"] == "bar" and result["rows"] and result["kpis"]
    assert result["tables"][0]["columns"] and result["sources"] and result["seconds"] >= 0
    retrieval = next(e for n, e in evts if n == "stage" and e["id"] == 3 and e["status"] == "done")
    assert retrieval["detail"]["tables"][0]["table"]
    # the application database remembers it
    assert client.get("/api/history").json()["items"][0]["question"] == "How many accounts per frequency?"
    stats = client.get("/api/stats").json()
    assert stats["total"] == 1 and stats["by_domain"] == {"financial": 1} and stats["success_rate"] == 1.0


def test_all_databases_routes_the_question_to_a_domain(project, tmp_path):
    run_pipeline()
    llm = FakeLLM(["SELECT COUNT(*) FROM account", "Two accounts."])
    client = TestClient(create_app(llm=llm, history_path=tmp_path / "h.db"))
    evts = events(client.get("/api/ask/stream", params={"question": "How many accounts are there?", "db": "all"}))
    domain = next(e for n, e in evts if n == "stage" and e["id"] == 2 and e["status"] == "done")["detail"]
    assert domain["mode"] == "auto" and 0 < domain["confidence"] <= 1 and domain["db_id"] in insights.LABELS


def test_unsafe_sql_is_refused_with_retries_and_history_says_failed(project, tmp_path):
    run_pipeline()
    client = TestClient(create_app(llm=FakeLLM(["DROP TABLE account"] * 3), history_path=tmp_path / "h.db"))
    evts = events(client.get("/api/ask/stream", params={"question": "Delete all the accounts", "db": "financial"}))
    result = evts[-1][1]
    assert evts[-1][0] == "result" and result["status"] == "failed" and result["attempts"] == 3
    refusals = [e["detail"] for n, e in evts if n == "stage" and e["id"] == 5 and e["status"] == "error"]
    assert [r["will_retry"] for r in refusals] == [True, True, False]
    assert "skipped" in [e["status"] for n, e in evts if n == "stage" and e["id"] == 7]
    assert client.get("/api/history").json()["items"][0]["status"] == "failed"
    assert client.get("/api/schema/financial").status_code == 200            # data untouched


def test_bad_requests_and_backend_errors_are_reported(project, tmp_path):
    run_pipeline()
    client = TestClient(create_app(llm=FakeLLM([]), history_path=tmp_path / "h.db"))
    assert client.get("/api/ask/stream", params={"question": "hello there", "db": "nope"}).status_code == 400
    assert client.get("/api/ask/stream", params={"question": "x", "db": "all"}).status_code == 422
    class Boom:
        def invoke(self, messages):
            raise RuntimeError("429 rate limit reached")
    boom = TestClient(create_app(llm=Boom(), history_path=tmp_path / "h2.db"))
    evts = events(boom.get("/api/ask/stream", params={"question": "How many accounts are there?", "db": "financial"}))
    assert evts[-1][0] == "failure" and "429" in evts[-1][1]["message"]
