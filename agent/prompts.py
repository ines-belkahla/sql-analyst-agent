"""The prompts. Messages are (role, text) pairs, accepted by every LangChain chat model."""

SQL_SYSTEM = """You are an expert SQLite analyst. Write ONE SQLite query that answers the question.
Rules:
- Use only the tables and columns of the schema below, with their exact names.
- Quote a name with double quotes if it contains spaces or special characters.
- Join tables through the FOREIGN KEY declarations of the DDL.
- Return only the columns the question asks for.
- Read-only: a single SELECT (WITH and UNION are fine). Never modify data.
- The sample rows show how values (dates, codes, text) are REALLY stored. Trust them over the descriptions,
  for example when filtering or extracting a year from a date.
- Answer exactly what is asked: if the question asks for ids, names or a number, return those columns only.
- If a hint is given, follow it.
Reply with the SQL only, inside a ```sql block, with no explanation."""

ANSWER_SYSTEM = """You answer a manager's question using ONLY the query result you are given.
Write 2 to 4 clear sentences in the language of the QUESTION (English if the question is in English),
even when the names or values in the result are in another language. Give the key numbers or names.
If the result is empty, say that no matching data was found. Do not mention SQL or tables."""


def sql_messages(state):
    parts = [
        f"Database: {state['db_id']}",
        f"## Tables (DDL)\n{state['schema_ddl']}",
        f"## Column descriptions\n{state['schema_docs']}",
    ]
    if state.get("schema_samples"):
        parts.append(f"## Sample rows (real values)\n{state['schema_samples']}")
    if state.get("evidence"):
        parts.append(f"## Hint\n{state['evidence']}")
    parts.append(f"## Question\n{state['question']}")
    if state.get("failures"):
        tried = "\n\n".join(f"SQL:\n{f['sql']}\nProblem: {f['error']}" for f in state["failures"])
        parts.append(f"## Your previous attempts failed. Fix the problem and do not repeat them.\n{tried}")
    return [("system", SQL_SYSTEM), ("human", "\n\n".join(parts))]


def answer_messages(state, preview_rows=20):
    rows = state["rows"][:preview_rows]
    note = "\n(only the first rows are shown)" if state.get("truncated") or len(state["rows"]) > preview_rows else ""
    result = f"Columns: {state['columns']}\nRows: {rows}{note}"
    return [("system", ANSWER_SYSTEM),
            ("human", f"Question: {state['question']}\n\nSQL used:\n{state['sql']}\n\nResult:\n{result}")]
