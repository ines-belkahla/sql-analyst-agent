"""Compare two variants on the SAME questions (a fair, paired comparison).

  python -m evaluation.generation.compare full top3_fk
  python -m evaluation.generation.compare full top3_fk --split dev

Why: while the benchmark is running, two variants can have a different number of finished questions, so their
accuracies cannot be compared directly. Here only the questions both variants have answered are used.

Reading the result:
  only A right / only B right   the questions where the two variants disagree: these decide the comparison
  sign-test p-value             small (< 0.05) = the difference is unlikely to be luck; large = it may well be luck
"""
import argparse
import json
from math import comb

import pandas as pd

from evaluation.generation import eval_execution


def sign_test_p(only_a, only_b):
    """Two-sided exact sign test on the questions where the variants disagree."""
    n = only_a + only_b
    if n == 0:
        return 1.0
    p = sum(comb(n, i) for i in range(min(only_a, only_b) + 1)) / 2 ** n
    return round(min(1.0, 2 * p), 3)


def compare(rows, a, b):
    df = pd.DataFrame(rows)
    pa, pb = (df[df["variant"] == v].set_index("question_id") for v in (a, b))
    common = pa.index.intersection(pb.index)
    pa, pb = pa.loc[common], pb.loc[common]
    ca, cb = pa["correct"].astype(bool), pb["correct"].astype(bool)
    only_a, only_b = int((ca & ~cb).sum()), int((~ca & cb).sum())
    by_db = {db: {a: round(float(ca[pa["db_id"] == db].mean()), 3), b: round(float(cb[pa["db_id"] == db].mean()), 3),
                  "questions": int((pa["db_id"] == db).sum())} for db in sorted(pa["db_id"].unique())}
    return {"questions_in_common": len(common),
            "accuracy": {a: round(float(ca.mean()), 3) if len(common) else None,
                         b: round(float(cb.mean()), 3) if len(common) else None},
            "both_right": int((ca & cb).sum()), f"only_{a}_right": only_a,
            f"only_{b}_right": only_b, "both_wrong": int((~ca & ~cb).sum()),
            "sign_test_p_value": sign_test_p(only_a, only_b),
            "avg_tables_sent": {a: round(float(pa["tables_sent"].mean()), 2) if len(common) else None,
                                b: round(float(pb["tables_sent"].mean()), 2) if len(common) else None},
            "by_database": by_db}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("variant_a", choices=list(eval_execution.VARIANTS))
    parser.add_argument("variant_b", choices=list(eval_execution.VARIANTS))
    parser.add_argument("--split", choices=["dev", "eval"], default="dev")
    parser.add_argument("--tag", default="", help="results file of a tagged run (see eval_execution --tag)")
    args = parser.parse_args(argv)
    store = eval_execution.RESULTS_DIR / f"generation_{args.split}{'_' + args.tag if args.tag else ''}.jsonl"
    if not store.exists():
        print(f"No results yet: {store}")
        return
    rows = [json.loads(line) for line in open(store, encoding="utf-8")]
    result = compare(rows, args.variant_a, args.variant_b)
    print(json.dumps(result, indent=2))
    if result["questions_in_common"] < 30:
        print("\nWarning: fewer than 30 questions in common, so the comparison is not reliable yet.")


if __name__ == "__main__":
    main()
