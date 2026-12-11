"""Faithfulness evaluation with fake LLMs (no API key, no Docker, no internet)."""
import json
from types import SimpleNamespace

import pytest

from data_engineering import data_api, select_subset
from data_engineering.processing import clean
from data_engineering.retrieval import index
from evaluation.datasets import build_eval_set
from evaluation.generation import eval_execution, eval_faithfulness as faith


def run_pipeline():
    select_subset.main()
    clean.main()
    build_eval_set.main()
    index.main()


class GoldLLM:
    def __init__(self):
        self.gold = {q["question"]: q["SQL"] for q in data_api.load_questions("dev")}

    def invoke(self, messages):
        text = messages[-1][1]
        question = max((q for q in self.gold if q in text), key=len)
        return SimpleNamespace(content=f"```sql\n{self.gold[question]}\n```")


class AnswerLLM:
    def __init__(self, text):
        self.text, self.calls = text, 0

    def invoke(self, messages):
        self.calls += 1
        return SimpleNamespace(content=self.text)


def test_extract_numbers():
    assert faith.extract_numbers("There are 4,167 accounts (12.5%).") == [(4167.0, 0), (12.5, 1)]
    assert faith.extract_numbers("Vettel hat 397,0 Punkte") == [(397.0, 1)]           # decimal comma
    assert faith.extract_numbers("13,5 % de 4\u202f167 comptes") == [(13.5, 1), (4167.0, 0)]   # French style
    assert faith.extract_numbers("columns A15 and A11") == []                       # names are not numbers
    assert faith.extract_numbers("on 1998-01-02") == [(1998.0, 0), (1.0, 0), (2.0, 0)]


@pytest.mark.parametrize("answer, rows, expected", [
    ("There are 4,167 accounts.", [[4167]], (1, 0)),
    ("There are 4,168 accounts.", [[4167]], (1, 1)),                                # invented number
    ("The share is 41.67%.", [[0.4167]], (1, 0)),                                   # fraction shown as percent
    ("I found 3 rows.", [["a"], ["b"], ["c"]], (1, 0)),                             # number of rows
    ("In 1998 there were 5.", [[5]], (2, 0)),                                       # 1998 comes from the question
    ("Account 12 has 7 loans.", [[12, 7]], (2, 0)),
    ("No matching data was found.", [], (0, 0)),
])
def test_numeric_grounding(answer, rows, expected):
    assert faith.numeric_grounding(answer, "How many in 1998?", ["c"], rows) == expected


def test_empty_result_must_be_acknowledged():
    good = faith.check_answer("No matching data was found.", "q", [], [])
    bad = faith.check_answer("There are 5 accounts.", "q", [], [])
    assert good["acknowledges_empty"] is True and good["numeric_grounding"] is None
    assert bad["acknowledges_empty"] is False and bad["n_unsupported_numbers"] == 1


def test_faithfulness_run_and_resume(project):
    run_pipeline()
    eval_execution.main(["--limit", "5", "--variants", "top3_fk"], llm=GoldLLM())
    llm = AnswerLLM("The result is 987654 accounts.")                              # an invented number
    faith.main(["--n", "3"], llm=llm)
    saved = json.load(open(project / "results" / "faithfulness_dev_top3_fk.json", encoding="utf-8"))
    assert saved["summary"]["all"]["answers"] == 3 and llm.calls == 3
    assert saved["summary"]["all"]["answers_with_an_unsupported_number"] == 3
    assert saved["summary"]["sql_correct"]["answers"] == 3                           # the gold LLM was always right
    faith.main(["--n", "3"], llm=llm)
    assert llm.calls == 3                                                           # nothing was asked twice


def test_ragas_faithfulness_with_a_scripted_judge(project):
    pytest.importorskip("ragas")
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    run_pipeline()
    eval_execution.main(["--limit", "3", "--variants", "top3_fk"], llm=GoldLLM())
    statements = json.dumps({"statements": ["First claim.", "Second claim."]})
    verdicts = json.dumps({"statements": [
        {"statement": "First claim.", "reason": "in the result", "verdict": 1},
        {"statement": "Second claim.", "reason": "not in the result", "verdict": 0}]})
    judge = FakeListChatModel(responses=[statements, verdicts] * 5)
    faith.main(["--n", "2", "--ragas"], llm=AnswerLLM("Two accounts."), judge=judge)
    saved = json.load(open(project / "results" / "faithfulness_dev_top3_fk.json", encoding="utf-8"))
    assert saved["summary"]["all"]["ragas_faithfulness"] == 0.5 and saved["summary"]["all"]["ragas_scored"] == 2
