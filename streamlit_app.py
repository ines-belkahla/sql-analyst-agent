"""Demo of the SQL analyst agent.

    docker compose up -d          # Qdrant must be running
    streamlit run streamlit_app.py

Ask a question in plain language: the agent finds the tables, writes the SQL, runs it read-only and explains the result.
"""
import os

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from agent.graph import run_agent
from data_engineering.config import DATABASES

load_dotenv()
st.set_page_config(page_title="SQL analyst agent", page_icon="🔎", layout="wide")

WHOLE = "Whole schema (no retrieval)"
MODES = {
    "Top 3 tables + foreign-key tables (recommended)": {"k": 3, "expand_fk": True},
    "Top 3 tables": {"k": 3, "expand_fk": False},
    WHOLE: {"all_tables": True},
}
FLOW = """digraph {
  rankdir=LR; node [shape=box, style=rounded];
  retrieve -> generate_sql -> validate -> execute -> answer;
  validate -> generate_sql [style=dashed, label=" retry "];
  execute -> generate_sql [style=dashed, label=" retry "];
}"""


@st.cache_resource(show_spinner=False)
def get_cached_llm():
    from agent.llm import get_llm
    return get_llm()


@st.cache_data(show_spinner=False)
def sample_questions(db_id):
    try:
        from data_engineering.data_api import load_questions
        return [q for q in load_questions("dev") if q["db_id"] == db_id][:15]
    except Exception:                      # question files not downloaded: the demo still works
        return []


def show(result):
    st.subheader("Answer")
    if result["error"]:
        st.error(result["answer"])
    else:
        st.markdown(result["answer"])

    left, right = st.columns([3, 2])
    with left:
        st.markdown("**SQL written by the agent**")
        st.code(result["sql"] or "-- no SQL", language="sql")
    with right:
        st.markdown("**Tables given to the LLM**")
        for item in result["retrieved"]:
            if item["via"] == "fk":
                note = "added: linked by a foreign key"
            elif item["via"] == "all":
                note = "whole schema"
            else:
                note = f"similarity {item['vector_score']}"
            st.markdown(f"- `{item['table']}` ({note})")

    if result["rows"]:
        st.markdown("**Result**")
        st.dataframe(pd.DataFrame(result["rows"], columns=result["columns"]), use_container_width=True)
        if result["truncated"]:
            st.caption("Only the first rows are shown.")
    with st.expander(f"Attempts: {result['attempts']}  |  Sources: {len(result['sources'])}"):
        for failure in result["failures"] or []:
            st.markdown("Failed attempt:")
            st.code(failure["sql"], language="sql")
            st.caption(failure["error"])
        st.markdown("**Sources**")
        for source in result["sources"]:
            st.markdown(f"- `{source}`")


st.title("SQL analyst agent")
st.caption("Retrieval (Qdrant + foreign keys) → LLM writes SQL → safety check → read-only execution → answer with sources")

with st.sidebar:
    db_id = st.selectbox("Database", list(DATABASES))
    mode = st.radio("Which tables does the LLM see?", list(MODES))
    rerank = st.checkbox("Rerank the tables (cross-encoder, slower)", disabled=mode == WHOLE)
    st.caption(f"LLM: `{os.getenv('LLM_MODEL', 'not set')}`")
    with st.expander("How it works"):
        st.graphviz_chart(FLOW)

examples = sample_questions(db_id)
by_question = {q["question"]: q for q in examples}
choice = st.selectbox("Sample questions (optional)", [""] + list(by_question))
question = st.text_area("Your question", value=choice, height=90, key=f"question_{db_id}_{choice}")
evidence = st.text_input("Hint (optional)", value=by_question.get(choice, {}).get("evidence", ""),
                         key=f"hint_{db_id}_{choice}")

if "history" not in st.session_state:
    st.session_state["history"] = []

if st.button("Ask", type="primary", disabled=not question.strip()):
    settings = {**MODES[mode], **({"rerank": True} if rerank and mode != WHOLE else {})}
    with st.spinner("The agent is working..."):
        try:
            result = run_agent(question.strip(), db_id, evidence, llm=get_cached_llm(), retrieval=settings)
        except Exception as error:
            st.error("The agent could not run. Is Qdrant running (docker compose up -d) and the LLM key set in .env? "
                     "A rate-limit error means waiting a little.")
            st.exception(error)
            st.stop()
    st.session_state["history"].insert(0, result)

if st.session_state["history"]:
    show(st.session_state["history"][0])
    older = st.session_state["history"][1:]
    if older:
        st.divider()
        st.markdown("**Earlier questions**")
        for old in older:
            with st.expander(old["question"]):
                show(old)
