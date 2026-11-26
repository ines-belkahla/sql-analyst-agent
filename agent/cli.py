"""Ask the agent from the terminal.

  python -m agent "How many accounts get a monthly statement?" --db financial
  python -m agent "Which drivers are British?" --db formula_1 --rerank
"""
import argparse

import pandas as pd

from agent.graph import run_agent
from data_engineering.config import DATABASES


def main(argv=None):
    parser = argparse.ArgumentParser(description="Ask a question about one of the databases.")
    parser.add_argument("question")
    parser.add_argument("--db", required=True, choices=DATABASES)
    parser.add_argument("--evidence", default="", help="optional hint")
    parser.add_argument("--rerank", action="store_true", help="rerank the retrieved tables")
    args = parser.parse_args(argv)

    result = run_agent(args.question, args.db, args.evidence, retrieval={"rerank": args.rerank})
    print(f"\nTables used : {', '.join(result['tables'])}")
    print(f"Attempts    : {result['attempts']}\n\nSQL:\n{result['sql']}\n")
    if result["rows"]:
        print(pd.DataFrame(result["rows"], columns=result["columns"]).head(20).to_string(index=False))
    print(f"\nAnswer:\n{result['answer']}\n\nSources: {', '.join(result['sources'])}")


if __name__ == "__main__":
    main()
