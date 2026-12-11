"""The LangGraph agent.

  retrieve -> generate_sql -> validate -> execute -> answer
                  ^             |           |
                  +-- retry ----+-----------+   (on an error, up to MAX_ATTEMPTS tries)

  retrieve      Qdrant search + reranker (optional) + foreign-key tables  (data_api.search_schema)
  generate_sql  the LLM writes one SQLite query, using the real DDL and the descriptions
  validate      sqlglot: exactly one read-only SELECT
  execute       SQLite opened read-only, row limit, time limit
  answer        the LLM explains the result in a few sentences; sources = the description files used
"""
import re
from typing import TypedDict

import sqlglot
from langgraph.graph import END, START, StateGraph
from sqlglot import expressions as exp

from agent import prompts
from agent.sql_tools import QueryError, get_ddl, get_samples, run_query, validate_sql
from data_engineering.data_api import get_table_documents, search_schema

MAX_ATTEMPTS = 3
DEFAULT_RETRIEVAL = {"k": 3, "expand_fk": True, "rerank": False}   # the setting that won on dev and eval


class AgentState(TypedDict, total=False):
    question: str
    db_id: str
    evidence: str          # optional hint (BIRD gives one for many questions)
    tables: list           # what retrieval returned (table, text, source, ...)
    schema_ddl: str
    schema_docs: str
    schema_samples: str
    sql: str
    error: str             # empty when the last step worked
    failures: list         # [{sql, error}] of the failed attempts
    attempts: int
    columns: list
    rows: list
    truncated: bool
    answer: str
    sources: list


def _text(response):
    """The text of an LLM reply (some providers return a list of content blocks)."""
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "".join(b if isinstance(b, str) else b.get("text", "") for b in content)
    return content


def extract_sql(text):
    match = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
    return (match.group(1) if match else text).strip().rstrip(";").strip()


def _tables_in_sql(sql):
    try:
        return {t.name.lower() for t in sqlglot.parse_one(sql, read="sqlite").find_all(exp.Table)}
    except sqlglot.errors.SqlglotError:
        return set()


def _fail(state, message):
    return {"error": message, "failures": state.get("failures", []) + [{"sql": state["sql"], "error": message}]}


def _next_after(state, ok_step):
    if not state.get("error"):
        return ok_step
    return "retry" if state["attempts"] < MAX_ATTEMPTS else "answer"


def build_graph(llm, retrieval=None, explain=True):
    """retrieval: settings of search_schema, or {"all_tables": True} to send the whole schema (no RAG).
    explain=False skips the LLM call that writes the final answer (used by the benchmark: cheaper)."""
    settings = {**DEFAULT_RETRIEVAL, **(retrieval or {})}
    all_tables = settings.pop("all_tables", False)

    def retrieve(state):
        if all_tables:
            hits = [{**doc, "score": None, "vector_score": None, "via": "all"}
                    for doc in get_table_documents(state["db_id"]).values()]
        else:
            hits = search_schema(state["question"], state["db_id"], **settings)
        return {"tables": hits,
                "schema_ddl": get_ddl(state["db_id"], [h["table"] for h in hits]),
                "schema_docs": "\n\n".join(h["text"] for h in hits),
                "schema_samples": get_samples(state["db_id"], [h["table"] for h in hits]),
                "attempts": 0, "error": "", "failures": []}

    def generate_sql(state):
        sql = extract_sql(_text(llm.invoke(prompts.sql_messages(state))))
        return {"sql": sql, "attempts": state["attempts"] + 1}

    def validate(state):
        ok, message = validate_sql(state["sql"])
        return {"error": ""} if ok else _fail(state, message)

    def execute(state):
        try:
            columns, rows, truncated = run_query(state["db_id"], state["sql"])
        except QueryError as error:
            return _fail(state, str(error))
        return {"columns": columns, "rows": rows, "truncated": truncated, "error": ""}

    def answer(state):
        if state.get("error"):
            text = (f"I could not produce a reliable answer after {state['attempts']} attempts. "
                    f"Last error: {state['error']}")
        elif explain:
            text = _text(llm.invoke(prompts.answer_messages(state)))
        else:
            text = ""
        used = _tables_in_sql(state.get("sql", ""))
        cited = [h for h in state["tables"] if h["table"].lower() in used] or state["tables"]   # only tables the SQL uses
        return {"answer": text.strip(), "sources": sorted({h["source"] for h in cited})}

    graph = StateGraph(AgentState)
    for name, node in [("retrieve", retrieve), ("generate_sql", generate_sql), ("validate", validate),
                       ("execute", execute), ("answer", answer)]:
        graph.add_node(name, node)
    graph.add_edge(START, "retrieve")
    graph.add_edge("retrieve", "generate_sql")
    graph.add_edge("generate_sql", "validate")
    graph.add_conditional_edges("validate", lambda s: _next_after(s, "execute"),
                                {"execute": "execute", "retry": "generate_sql", "answer": "answer"})
    graph.add_conditional_edges("execute", lambda s: _next_after(s, "answer"),
                                {"retry": "generate_sql", "answer": "answer"})
    graph.add_edge("answer", END)
    return graph.compile()


def run_agent(question, db_id, evidence="", llm=None, retrieval=None, explain=True):
    """Ask one question. Returns a dict: sql, columns, rows, answer, sources, tables, attempts, error, failures."""
    if llm is None:
        from agent.llm import get_llm
        llm = get_llm()
    state = build_graph(llm, retrieval, explain).invoke({"question": question, "db_id": db_id, "evidence": evidence})
    return {"question": question, "db_id": db_id, "sql": state.get("sql"),
            "columns": state.get("columns"), "rows": state.get("rows"), "truncated": state.get("truncated"),
            "answer": state.get("answer"), "sources": state.get("sources"),
            "tables": [h["table"] for h in state.get("tables", [])],
            "retrieved": [{"table": h["table"], "via": h.get("via", "vector"), "vector_score": h.get("vector_score")}
                          for h in state.get("tables", [])],
            "attempts": state.get("attempts"), "error": state.get("error"), "failures": state.get("failures")}
