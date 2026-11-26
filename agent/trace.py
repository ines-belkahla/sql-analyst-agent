"""See what the agent does, step by step (retrieval scores, every SQL attempt, errors, answer).

  python -m agent.trace "How many accounts get a monthly statement?" --db financial
  python -m agent.trace "..." --db formula_1 --rerank

It first prints the graph as Mermaid text (paste it on https://mermaid.live to see the diagram), then every
node of the LangGraph as it runs.
"""
import argparse

from agent.graph import build_graph
from data_engineering.config import DATABASES


def describe(node, update):
    if node == "retrieve":
        rows = [f"    {h['table']:<22}" + ("added by foreign key" if h.get("via") == "fk"
                                           else f"vector score {h['vector_score']}") for h in update["tables"]]
        return "tables sent to the LLM:\n" + "\n".join(rows)
    if node == "generate_sql":
        return f"attempt {update['attempts']}, SQL written by the LLM:\n    " + update["sql"].replace("\n", "\n    ")
    if node == "validate":
        return "ERROR: " + update["error"] if update.get("error") else "ok: one read-only SELECT"
    if node == "execute":
        return "ERROR: " + update["error"] if update.get("error") else f"ok: {len(update['rows'])} row(s)"
    if node == "answer":
        return update["answer"] + "\n    sources: " + ", ".join(update["sources"])
    return str(update)


def main(argv=None, llm=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("question")
    parser.add_argument("--db", required=True, choices=DATABASES)
    parser.add_argument("--evidence", default="")
    parser.add_argument("--rerank", action="store_true")
    args = parser.parse_args(argv)
    if llm is None:
        from agent.llm import get_llm
        llm = get_llm()

    app = build_graph(llm, {"rerank": args.rerank})
    print("GRAPH (Mermaid):\n" + app.get_graph().draw_mermaid())
    inputs = {"question": args.question, "db_id": args.db, "evidence": args.evidence}
    for step, update in enumerate(app.stream(inputs, stream_mode="updates"), start=1):
        for node, values in update.items():
            print(f"[{step}] {node}\n  {describe(node, values)}\n")


if __name__ == "__main__":
    main()
