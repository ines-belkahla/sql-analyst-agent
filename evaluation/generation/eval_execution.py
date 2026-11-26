"""STEP 6 - Execution accuracy of the agent (needs Qdrant running and the LLM from .env).

For each question the agent writes SQL. We run that SQL and the reference SQL on the database and compare the
two results (BIRD "execution accuracy": the same set of rows = correct; a query that fails = wrong).

Four ways of giving the schema to the LLM are compared:
  full            the whole schema (no RAG): the baseline to beat
  top3            the 3 closest tables (Qdrant)
  top3_fk         top 3 + the tables that link them (foreign keys)
  top3_fk_rerank  same, with the cross-encoder reranker

  python -m evaluation.generation.eval_execution --limit 12              # try on 12 questions first
  python -m evaluation.generation.eval_execution                         # 4 variants x 116 dev questions
  python -m evaluation.generation.eval_execution --variants full top3_fk
  python -m evaluation.generation.eval_execution --sleep 6               # if the LLM answers "429 / quota"
  python -m evaluation.generation.eval_execution --ids 145 152 --variants top3_fk --tag v2   # retest some failures

Stopped or crashed? Run the same command again: finished (question, variant) pairs are skipped.
Use --split eval ONLY once, at the very end, for the variant you chose.

Files in evaluation/results/: generation_<split>.jsonl (one line per question and variant),
generation_metrics_<split>.json (the summary) and generation_details_<split>.csv.
"""
import argparse
import json
import random
import re
import time

import pandas as pd

from agent.graph import run_agent
from agent.sql_tools import QueryError, run_query
from data_engineering.config import RESULTS_DIR
from data_engineering.data_api import load_questions

VARIANTS = {
    "full": {"all_tables": True},
    "top3": {"k": 3, "expand_fk": False, "rerank": False},
    "top3_fk": {"k": 3, "expand_fk": True, "rerank": False},
    "top3_fk_rerank": {"k": 3, "expand_fk": True, "rerank": True},
}
BIG = 1_000_000          # compare the complete results, not the 200 rows shown to the LLM
_gold_cache = {}


def _norm(value):
    return round(value, 6) if isinstance(value, float) else value


def same_result(predicted, gold):
    """BIRD's rule: the two results contain the same set of rows."""
    as_set = lambda rows: {tuple(_norm(v) for v in row) for row in rows}
    return as_set(predicted) == as_set(gold)


def gold_rows(q):
    if q["question_id"] not in _gold_cache:
        _gold_cache[q["question_id"]] = run_query(q["db_id"], q["SQL"], max_rows=BIG, timeout_s=120)[1]
    return _gold_cache[q["question_id"]]


def evaluate_one(q, variant, llm, with_evidence):
    start = time.monotonic()
    result = run_agent(q["question"], q["db_id"], q.get("evidence", "") if with_evidence else "",
                       llm=llm, retrieval=VARIANTS[variant], explain=False)
    correct, note = False, result["error"] or ""
    if not result["error"]:
        try:
            predicted = run_query(q["db_id"], result["sql"], max_rows=BIG, timeout_s=120)[1]
            correct = same_result(predicted, gold_rows(q))
        except QueryError as error:
            note = f"re-run failed: {error}"
    sent = {t.lower() for t in result["tables"]}
    return {"question_id": q["question_id"], "db_id": q["db_id"], "difficulty": q["difficulty"],
            "variant": variant, "correct": bool(correct), "attempts": result["attempts"], "error": note,
            "pred_sql": result["sql"], "gold_sql": q["SQL"], "tables": ";".join(result["tables"]),
            "tables_sent": len(sent), "all_gold_tables_sent": set(q["gold_tables"]) <= sent,
            "seconds": round(time.monotonic() - start, 1)}


class StopBenchmark(Exception):
    """Stop the run cleanly (daily quota used up, or --max-runs reached). Finished work is already saved."""


_DELAY = re.compile(r"(?:try again|retry) in\s*((?:\d+(?:\.\d+)?\s*[hms]\s*)+)", re.I)
MAX_WAIT = 20 * 60        # never wait more than 20 minutes for a quota to come back


def _is_daily_quota(error):
    text = str(error)
    return "PerDay" in text or "per day" in text.lower()


def retry_delay_seconds(error):
    """The wait asked for by an API error ("Please try again in 7m12.5s"), or None."""
    match = _DELAY.search(str(error))
    if not match:
        return None
    units = {"h": 3600, "m": 60, "s": 1}
    return sum(float(n) * units[u.lower()] for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", match.group(1), re.I))


def call_with_retries(fn, tries=5, wait=30):
    """Call fn(); on an API limit wait as long as the error asks, then try again (see MAX_WAIT)."""
    for attempt in range(1, tries + 1):
        try:
            return fn()
        except Exception as error:                               # API limit, network, ...
            delay = retry_delay_seconds(error)
            if (delay is not None and delay > MAX_WAIT) or (delay is None and _is_daily_quota(error)):
                when = f" (it says to retry in about {delay / 60:.0f} min)" if delay else ""
                raise StopBenchmark(f"The LLM quota is used up{when}. Everything finished so far is saved. "
                                    "Run the same command later, or use another model/provider.") from error
            pause = delay + 2 if delay is not None else wait
            reason = " ".join(str(error).split())[:200]                 # which limit? (tokens/minute, tokens/day, ...)
            print(f"   LLM/API problem ({type(error).__name__}); waiting {pause:.0f} s ({attempt}/{tries})\n     {reason}")
            time.sleep(pause)
    return None


def run_with_retries(q, variant, llm, with_evidence, tries=5, wait=30):
    return call_with_retries(lambda: evaluate_one(q, variant, llm, with_evidence), tries, wait)


def _mean(series):
    return round(float(series.mean()), 3) if len(series) else None


def summarize(rows):
    df = pd.DataFrame(rows)
    summary = {}
    for variant, g in df.groupby("variant", sort=False):
        summary[variant] = {
            "questions": len(g),
            "execution_accuracy": _mean(g["correct"]),
            "by_database": g.groupby("db_id")["correct"].mean().round(3).to_dict(),
            "by_difficulty": g.groupby("difficulty")["correct"].mean().round(3).to_dict(),
            "accuracy_if_all_needed_tables_sent": _mean(g[g["all_gold_tables_sent"]]["correct"]),
            "accuracy_if_a_needed_table_missing": _mean(g[~g["all_gold_tables_sent"]]["correct"]),
            "avg_tables_sent": round(float(g["tables_sent"].mean()), 2),
            "avg_attempts": round(float(g["attempts"].mean()), 2),
            "no_valid_sql": int((g["error"] != "").sum()),
            "avg_seconds_per_question": round(float(g["seconds"].mean()), 1),
        }
    return summary


def main(argv=None, llm=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "eval"], default="dev")
    parser.add_argument("--variants", nargs="+", choices=list(VARIANTS), default=list(VARIANTS))
    parser.add_argument("--limit", type=int, help="random sample of N questions (fixed seed)")
    parser.add_argument("--sleep", type=float, default=0, help="seconds to wait between LLM runs")
    parser.add_argument("--ids", nargs="+", type=int, help="run only these question ids (to retest failures)")
    parser.add_argument("--tag", default="", help="name for a separate results file (e.g. v2 after a prompt change)")
    parser.add_argument("--max-runs", type=int, help="stop after N new agent runs (to fit a daily LLM quota)")
    parser.add_argument("--no-evidence", action="store_true", help="do not give BIRD's hint to the LLM")
    parser.add_argument("--restart", action="store_true", help="forget the previous results of this split")
    args = parser.parse_args([] if argv is None else argv)
    if llm is None:
        from agent.llm import get_llm
        llm = get_llm()

    _gold_cache.clear()
    questions = load_questions(args.split)
    if args.ids:
        questions = [q for q in questions if q["question_id"] in set(args.ids)]
    elif args.limit:
        keep = set(random.Random(0).sample(range(len(questions)), min(args.limit, len(questions))))
        questions = [q for i, q in enumerate(questions) if i in keep]

    tag = args.split + ("_noevidence" if args.no_evidence else "") + (f"_{args.tag}" if args.tag else "")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    store = RESULTS_DIR / f"generation_{tag}.jsonl"
    if args.restart and store.exists():
        store.unlink()
    rows = [json.loads(line) for line in open(store, encoding="utf-8")] if store.exists() else []
    done = {(r["question_id"], r["variant"]) for r in rows}

    new_runs = 0
    try:
        for variant in args.variants:
            todo = [q for q in questions if (q["question_id"], variant) not in done]
            print(f"\n== {variant}: {len(todo)} question(s) to run ({len(questions) - len(todo)} already done)")
            for n, q in enumerate(todo, start=1):
                if args.max_runs and new_runs >= args.max_runs:
                    raise StopBenchmark(f"Reached --max-runs {args.max_runs}. Run the same command later to continue.")
                row = run_with_retries(q, variant, llm, not args.no_evidence)
                if row is None:
                    print(f"   skipped {q['question_id']} (run the command again to retry it)")
                    continue
                new_runs += 1
                rows.append(row)
                with open(store, "a", encoding="utf-8") as out:
                    out.write(json.dumps(row) + "\n")
                print(f"   [{n}/{len(todo)}] {q['db_id']:<13} {'OK   ' if row['correct'] else 'WRONG'} "
                      f"attempts={row['attempts']} {row['error'][:60]}")
                time.sleep(args.sleep)
    except StopBenchmark as stop:
        print(f"\n!! {stop}")

    wanted = {q["question_id"] for q in questions}
    rows = [r for r in rows if r["variant"] in args.variants and r["question_id"] in wanted]
    if not rows:
        print("Nothing to summarise.")
        return
    summary = summarize(rows)
    (RESULTS_DIR / f"generation_metrics_{tag}.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    pd.DataFrame(rows).to_csv(RESULTS_DIR / f"generation_details_{tag}.csv", index=False)
    table = pd.DataFrame(summary).T[["questions", "execution_accuracy", "avg_tables_sent", "avg_attempts", "no_valid_sql"]]
    print("\n" + table.to_string())


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
