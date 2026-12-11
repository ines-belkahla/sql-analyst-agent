"""STEP 7 - Faithfulness of the written answers: is every claim of the answer supported by the query result?

The benchmark of step 6 does not write answers (to save LLM calls). Here, for a random sample of questions whose
SQL ran without error, we run the SQL again, ask the LLM to write the answer (1 call), and measure faithfulness two ways:

  1. Numeric grounding (free, deterministic): every number in the answer must appear in the result rows
     (or be the number of rows, or come from the question). Reports the share of answers with an invented number.
  2. RAGAS faithfulness (--ragas, LLM judge): RAGAS splits the answer into statements and asks a judge LLM whether
     each statement is supported by the context (= the SQL and its result). Score = supported / total.
     About 2 extra LLM calls per answer, so use a small sample (20-30).

  python -m evaluation.generation.eval_faithfulness --from-tag v2b --n 20
  python -m evaluation.generation.eval_faithfulness --from-tag v2b --n 20 --ragas       (pip install ragas first)
  python -m evaluation.generation.eval_faithfulness --from-tag v2b --n 20 --ragas --judge-model groq:<another-model>

--from-tag is the --tag of the benchmark run that holds the SQL (its generation_<split>_<tag>.jsonl file).
Resumable: answers and scores already computed are kept. Results: evaluation/results/faithfulness_*.json
Faithful does not mean correct: an answer can be faithful to a result that came from a wrong SQL.
"""
import argparse
import json
import random
import re
import warnings

from agent import prompts
from agent.graph import _text
from agent.sql_tools import QueryError, run_query
from evaluation.generation import eval_execution
from evaluation.generation.eval_execution import StopBenchmark, call_with_retries

PREVIEW_ROWS = 20                                   # rows the LLM sees (same as the answer prompt)
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:[,\u202f\u00a0]\d{3})+|\d+)(?:[.,](\d+))?")
_NO_DATA = re.compile(r"\b(no|none|nothing|not found|empty|zero)\b", re.I)


# ---------- 1. numeric grounding (no LLM) ----------
def extract_numbers(text):
    """[(value, decimals)] for each number of a text: '4,167' -> 4167, '12.5%' -> 12.5, '397,0' -> 397.0 (decimal comma)."""
    return [(float(re.sub(r"[,\u202f\u00a0]", "", whole) + ("." + frac if frac else "")), len(frac or ""))
            for whole, frac in _NUMBER.findall(text or "")]


def result_numbers(question, columns, rows):
    """Every number the answer is allowed to use: the question's, the result cells', and the number of rows."""
    allowed = {float(len(rows))}
    allowed |= {value for value, _ in extract_numbers(question)}
    for row in rows[:PREVIEW_ROWS]:
        for cell in row:
            if isinstance(cell, bool) or cell is None:
                continue
            if isinstance(cell, (int, float)):
                allowed.add(float(cell))
            else:
                allowed |= {value for value, _ in extract_numbers(str(cell))}
    return allowed


def is_supported(value, decimals, allowed):
    tolerance = 0.5 * 10 ** -decimals + 1e-9           # '41.67' accepts 0.41667 (shown as a percentage)
    return any(abs(value - c) <= tolerance for a in allowed for c in (a, a * 100))


def numeric_grounding(answer, question, columns, rows):
    """(numbers in the answer, unsupported numbers). The answer's own numbers must come from the result."""
    allowed = result_numbers(question, columns, rows)
    numbers = extract_numbers(answer)
    unsupported = [v for v, d in numbers if not is_supported(v, d, allowed)]
    return len(numbers), len(unsupported)


def check_answer(answer, question, columns, rows):
    n_numbers, n_unsupported = numeric_grounding(answer, question, columns, rows)
    return {"n_numbers": n_numbers, "n_unsupported_numbers": n_unsupported,
            "numeric_grounding": round(1 - n_unsupported / n_numbers, 3) if n_numbers else None,
            "empty_result": not rows,
            "acknowledges_empty": bool(_NO_DATA.search(answer or "")) if not rows else None}


# ---------- 2. RAGAS faithfulness (LLM judge) ----------
def ragas_faithfulness(question, answer, sql, columns, rows, judge):
    contexts = [f"SQL executed: {sql}", f"Result columns: {columns}\nResult rows: {rows[:PREVIEW_ROWS]}"]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                    # ragas 0.4 announces that this import path will move
        from ragas.dataset_schema import SingleTurnSample  # imported here: ragas is optional
        from ragas.llms import LangchainLLMWrapper
        from ragas.metrics import Faithfulness

        metric = Faithfulness(llm=LangchainLLMWrapper(judge))
        score = metric.single_turn_score(SingleTurnSample(user_input=question, response=answer,
                                                          retrieved_contexts=contexts))
    return None if score is None or score != score else round(float(score), 3)      # NaN -> None


# ---------- summary ----------
def _mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 3) if values else None


def summarize(items):
    def block(group):
        with_numbers = [i for i in group if i["n_numbers"]]
        empty = [i for i in group if i["empty_result"]]
        return {"answers": len(group),
                "numeric_grounding": _mean([i["numeric_grounding"] for i in group]),
                "answers_with_numbers": len(with_numbers),
                "answers_with_an_unsupported_number": sum(1 for i in with_numbers if i["n_unsupported_numbers"]),
                "empty_results": len(empty),
                "empty_results_acknowledged": sum(1 for i in empty if i["acknowledges_empty"]),
                "ragas_faithfulness": _mean([i.get("ragas_faithfulness") for i in group]),
                "ragas_scored": sum(1 for i in group if i.get("ragas_faithfulness") is not None)}
    return {"all": block(items),
            "sql_correct": block([i for i in items if i["correct"]]),
            "sql_wrong": block([i for i in items if not i["correct"]])}


def main(argv=None, llm=None, judge=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "eval"], default="dev")
    parser.add_argument("--from-tag", default="", help="--tag of the benchmark run that holds the SQL")
    parser.add_argument("--variant", choices=list(eval_execution.VARIANTS), default="top3_fk")
    parser.add_argument("--n", type=int, default=20, help="random sample of N answers (fixed seed)")
    parser.add_argument("--ragas", action="store_true", help="also compute RAGAS faithfulness (LLM judge)")
    parser.add_argument("--judge-model", help="LLM_MODEL-style name for the judge, e.g. groq:<model> (default: same LLM)")
    args = parser.parse_args([] if argv is None else argv)

    suffix = f"_{args.from_tag}" if args.from_tag else ""
    source = eval_execution.RESULTS_DIR / f"generation_{args.split}{suffix}.jsonl"
    if not source.exists():
        print(f"No benchmark results in {source}. Run eval_execution first (and give its --tag with --from-tag).")
        return
    generated = [json.loads(line) for line in open(source, encoding="utf-8")]
    candidates = sorted((r for r in generated if r["variant"] == args.variant and not r["error"]),
                        key=lambda r: r["question_id"])
    chosen = random.Random(0).sample(candidates, min(args.n, len(candidates)))
    questions = {q["question_id"]: q["question"] for q in eval_execution.load_questions(args.split)}

    if llm is None:
        from agent.llm import get_llm
        llm = get_llm()
    if args.ragas and judge is None:
        if args.judge_model:
            from langchain.chat_models import init_chat_model
            judge = init_chat_model(args.judge_model, temperature=0)
        else:
            judge = llm

    store = eval_execution.RESULTS_DIR / f"faithfulness_{args.split}{suffix}_{args.variant}.json"
    eval_execution.RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    items = json.load(open(store, encoding="utf-8"))["items"] if store.exists() else {}

    def save():
        store.write_text(json.dumps({"items": items, "summary": summarize(list(items.values()))}, indent=2),
                         encoding="utf-8")

    try:
        for n, row in enumerate(chosen, start=1):
            key = str(row["question_id"])
            if key not in items:
                try:
                    columns, rows, truncated = run_query(row["db_id"], row["pred_sql"])
                except QueryError as error:
                    print(f"   skipped {key}: the SQL no longer runs ({error})")
                    continue
                question = questions[row["question_id"]]
                state = {"question": question, "sql": row["pred_sql"], "columns": columns, "rows": rows,
                         "truncated": truncated}
                answer = call_with_retries(lambda: _text(llm.invoke(prompts.answer_messages(state))))
                if answer is None:
                    print(f"   skipped {key}: the LLM did not answer (run the command again to retry it)")
                    continue
                answer = answer.strip()
                items[key] = {"question_id": row["question_id"], "db_id": row["db_id"], "correct": row["correct"],
                              "question": question, "sql": row["pred_sql"], "columns": columns,
                              "rows": rows[:PREVIEW_ROWS], "answer": answer,
                              **check_answer(answer, question, columns, rows)}
                save()
            item = items[key]
            if args.ragas and item.get("ragas_faithfulness") is None and not item.get("ragas_error"):
                try:
                    item["ragas_faithfulness"] = call_with_retries(
                        lambda: ragas_faithfulness(item["question"], item["answer"], item["sql"],
                                                   item["columns"], item["rows"], judge), tries=3)
                except StopBenchmark:
                    raise
                except ImportError:
                    print("RAGAS is not installed: run  pip install ragas  and use --ragas again.")
                    break
                except Exception as error:                         # a parsing problem of the judge, ...
                    item["ragas_error"] = " ".join(str(error).split())[:200]
                save()
            print(f"   [{n}/{len(chosen)}] {item['db_id']:<13} grounding={item['numeric_grounding']} "
                  f"ragas={item.get('ragas_faithfulness')}  {item['answer'][:70]!r}")
    except StopBenchmark as stop:
        print(f"\n!! {stop}")

    if items:
        save()
        print(json.dumps(summarize(list(items.values())), indent=2))


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
