"""The execution-accuracy benchmark, with fake LLMs (no API key, no Docker, no internet)."""
import json
from types import SimpleNamespace

from data_engineering import data_api, select_subset
from data_engineering.processing import clean
from data_engineering.retrieval import index, rerank
from evaluation.datasets import build_eval_set
from evaluation.generation import compare, eval_execution


def run_pipeline():
    select_subset.main()
    clean.main()
    build_eval_set.main()
    index.main()


class GoldLLM:
    """Answers every question with its reference SQL (found in the prompt), and counts the calls."""
    def __init__(self):
        self.gold = {q["question"]: q["SQL"] for q in data_api.load_questions("dev")}
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        text = messages[-1][1]
        question = max((q for q in self.gold if q in text), key=len)
        return SimpleNamespace(content=f"```sql\n{self.gold[question]}\n```")


class WrongLLM:
    def invoke(self, messages):
        return SimpleNamespace(content="SELECT 999999 AS nothing")


class FakeReranker:
    def predict(self, pairs):
        return [float(len(set(q.lower().split()) & set(t.lower().split()))) for q, t in pairs]


def read(project, name):
    return json.load(open(project / "results" / name, encoding="utf-8"))


def test_same_result_rules():
    assert eval_execution.same_result([[1, "a"], [2, "b"]], [[2, "b"], [1, "a"]])      # order does not matter
    assert eval_execution.same_result([[0.1 + 0.2]], [[0.3]])                          # float noise
    assert not eval_execution.same_result([[1]], [[2]])
    assert not eval_execution.same_result([[1, 2]], [[2, 1]])                          # column order matters


def test_gold_llm_gets_full_marks_on_every_variant(project, monkeypatch):
    run_pipeline()
    monkeypatch.setattr(rerank, "get_reranker", lambda: FakeReranker())
    eval_execution.main(["--limit", "6"], llm=GoldLLM())
    summary = read(project, "generation_metrics_dev.json")
    assert set(summary) == set(eval_execution.VARIANTS)
    for variant, values in summary.items():
        assert values["execution_accuracy"] == 1.0, variant
        assert values["avg_attempts"] == 1.0 and values["no_valid_sql"] == 0
    assert summary["full"]["avg_tables_sent"] >= summary["top3"]["avg_tables_sent"]


def test_wrong_llm_gets_zero(project):
    run_pipeline()
    eval_execution.main(["--limit", "4", "--variants", "top3_fk"], llm=WrongLLM())
    assert read(project, "generation_metrics_dev.json")["top3_fk"]["execution_accuracy"] == 0.0


def test_rerun_resumes_without_new_llm_calls(project):
    run_pipeline()
    llm = GoldLLM()
    eval_execution.main(["--limit", "5", "--variants", "top3"], llm=llm)
    first_calls = llm.calls
    eval_execution.main(["--limit", "5", "--variants", "top3"], llm=llm)
    assert llm.calls == first_calls                                   # everything was already done
    lines = open(project / "results" / "generation_dev.jsonl", encoding="utf-8").read().splitlines()
    assert len(lines) == 5


class QuotaLLM:
    def invoke(self, messages):
        raise RuntimeError("429 RESOURCE_EXHAUSTED: Generate content requests per day limit exceeded (PerDay)")


def test_daily_quota_stops_cleanly(project, capsys):
    run_pipeline()
    eval_execution.main(["--limit", "4", "--variants", "top3"], llm=QuotaLLM())       # must not wait or loop
    assert "quota is used up" in capsys.readouterr().out


def test_max_runs_limits_new_runs(project):
    run_pipeline()
    eval_execution.main(["--limit", "6", "--variants", "top3", "--max-runs", "2"], llm=GoldLLM())
    lines = open(project / "results" / "generation_dev.jsonl", encoding="utf-8").read().splitlines()
    assert len(lines) == 2


def test_sign_test_and_paired_compare(project, capsys):
    assert compare.sign_test_p(0, 0) == 1.0
    assert compare.sign_test_p(5, 5) == 1.0
    assert compare.sign_test_p(10, 0) < 0.01
    run_pipeline()
    eval_execution.main(["--limit", "5", "--variants", "full", "top3_fk"], llm=GoldLLM())
    capsys.readouterr()
    compare.main(["full", "top3_fk"])
    out = capsys.readouterr().out
    assert '"questions_in_common": 5' in out and '"both_right": 5' in out


def test_retry_delay_is_read_from_the_error():
    parse = eval_execution.retry_delay_seconds
    assert parse(Exception("Please try again in 7m12.5s.")) == 432.5
    assert parse(Exception("Please retry in 8h59m0.5s")) == 8 * 3600 + 59 * 60 + 0.5
    assert parse(Exception("Please try again in 59.04s")) == 59.04
    assert parse(Exception("something else")) is None


class RateLimitOnceLLM(GoldLLM):
    """Fails once with a short 'try again in' message, then works."""
    def __init__(self):
        super().__init__()
        self.failed = False

    def invoke(self, messages):
        if not self.failed:
            self.failed = True
            raise RuntimeError("Rate limit reached ... Please try again in 3s.")
        return super().invoke(messages)


def test_short_rate_limit_waits_then_continues(project, monkeypatch):
    run_pipeline()
    waits = []
    monkeypatch.setattr(eval_execution.time, "sleep", lambda seconds: waits.append(seconds))
    eval_execution.main(["--limit", "2", "--variants", "top3"], llm=RateLimitOnceLLM())
    assert 5 in waits                                              # waited 3 s + 2 s margin
    lines = open(project / "results" / "generation_dev.jsonl", encoding="utf-8").read().splitlines()
    assert len(lines) == 2                                         # and nothing was skipped


class LongLimitLLM:
    def invoke(self, messages):
        raise RuntimeError("Rate limit reached on tokens per day. Please try again in 3h2m.")


def test_long_rate_limit_stops_cleanly(project, capsys):
    run_pipeline()
    eval_execution.main(["--limit", "3", "--variants", "top3"], llm=LongLimitLLM())
    assert "quota is used up" in capsys.readouterr().out


def test_ids_and_tag_give_a_separate_small_run(project):
    run_pipeline()
    questions = data_api.load_questions("dev")
    wanted = [questions[0]["question_id"], questions[1]["question_id"]]
    eval_execution.main(["--ids", *map(str, wanted), "--variants", "top3_fk", "--tag", "v2"], llm=GoldLLM())
    lines = open(project / "results" / "generation_dev_v2.jsonl", encoding="utf-8").read().splitlines()
    assert sorted(json.loads(line)["question_id"] for line in lines) == sorted(wanted)
    assert not (project / "results" / "generation_dev.jsonl").exists()
    compare.main(["top3_fk", "top3_fk", "--tag", "v2"])
