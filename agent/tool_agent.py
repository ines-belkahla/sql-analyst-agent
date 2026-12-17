"""The tool-calling agent: the LLM decides on its own which MCP tools to call, in which order.

    python -m agent.tool_agent "Which drivers are British?" --db formula_1

How it differs from the fixed pipeline (agent/graph.py):
  graph.py       Python calls retrieve -> generate SQL -> validate -> execute, always in that order;
                 the LLM only writes SQL as text.
  tool_agent.py  the LLM receives the tools published by our MCP server (mcp_server.py) and chooses
                 which ones to call (find_tables, table_ddl, run_sql), reads each result, retries
                 after an error, and writes the answer when it has the data.

The tools reach the LLM through MCP: this script starts mcp_server.py, connects to it as an MCP
client, and turns its tools into LangChain tools (langchain-mcp-adapters).
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

from agent.graph import _text
from data_engineering.config import DATABASES

ROOT = Path(__file__).resolve().parents[1]
AGENT_TOOLS = {"databases", "find_tables", "table_ddl", "run_sql"}   # not "ask": that is the other agent
MAX_STEPS = 12                                                     # tool calls + answers, a safety limit

SYSTEM = """You are a SQL analyst for the SQLite database "{db_id}". Answer the manager's question with real data,
using your tools:
1. find_tables: find the tables relevant to the question (it also returns their source files).
2. table_ddl: read the exact columns, keys and sample values of those tables BEFORE writing SQL.
3. run_sql: run ONE read-only SELECT. If it returns an error, fix the query and call run_sql again.
Rules:
- Never guess a number: every figure in your answer must come from a run_sql result.
- Use the exact table and column names shown by table_ddl; trust the sample values for formats (dates, codes).
- Finish with 2 to 4 clear sentences in the language of the question, without SQL,
  then a last line "Sources:" listing the source files of the tables your query used."""


def make_agent(llm, tools, system):
    """LangChain 1.x has create_agent; older versions have LangGraph's create_react_agent."""
    try:
        from langchain.agents import create_agent
        return create_agent(llm, tools, system_prompt=system)
    except ImportError:
        from langgraph.prebuilt import create_react_agent
        return create_react_agent(llm, tools, prompt=system)


def server_connection():
    """How to start our MCP server: same Python, same folder, same environment variables."""
    return {"transport": "stdio", "command": sys.executable, "args": [str(ROOT / "mcp_server.py")],
            "cwd": str(ROOT), "env": dict(os.environ)}


async def stream_tool_agent(question, db_id, llm=None):
    """Yield each message of the run as it happens: the LLM's tool calls, the tool results, the final answer.
    Used by the web app (Agentic mode) to show the steps live."""
    if llm is None:
        from agent.llm import get_llm
        llm = get_llm()
    client = MultiServerMCPClient({"sql": server_connection()})
    async with client.session("sql") as session:                 # one server process for the whole question
        tools = [t for t in await load_mcp_tools(session) if t.name in AGENT_TOOLS]
        agent = make_agent(llm, tools, SYSTEM.format(db_id=db_id))
        inputs = {"messages": [("user", f"Database: {db_id}\nQuestion: {question}")]}
        async for update in agent.astream(inputs, {"recursion_limit": 2 * MAX_STEPS + 1}, stream_mode="updates"):
            for values in update.values():
                for message in (values or {}).get("messages", []):
                    yield message


async def run_tool_agent(question, db_id, llm=None, on_step=None):
    """Ask one question. Returns {answer, tool_calls, steps, error}. on_step(message) is called for each step."""
    messages, error = [], ""
    try:
        async for message in stream_tool_agent(question, db_id, llm):
            messages.append(message)
            if on_step:
                on_step(message)
    except Exception as exc:                                      # step limit reached, LLM error, ...
        error = " ".join(str(exc).split())[:300]
    final = next((m for m in reversed(messages) if getattr(m, "type", "") == "ai" and not getattr(m, "tool_calls", None)), None)
    calls = [{"tool": c["name"], "args": c["args"]} for m in messages for c in (getattr(m, "tool_calls", None) or [])]
    return {"question": question, "db_id": db_id, "answer": _text(final).strip() if final else "",
            "tool_calls": calls, "steps": len(messages), "error": error}


def print_step(message):
    """Show the LLM's decisions as they happen."""
    if getattr(message, "type", "") == "ai":
        for call in getattr(message, "tool_calls", None) or []:
            args = ", ".join(f"{k}={str(v)[:120]!r}" for k, v in call["args"].items())
            print(f"\n→ the LLM calls {call['name']}({args})", flush=True)
    elif getattr(message, "type", "") == "tool":
        text = " ".join(_text(message).split())
        print(f"← {message.name} returned: {text[:220]}{'…' if len(text) > 220 else ''}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Ask a question; the LLM chooses which MCP tools to call.")
    parser.add_argument("question")
    parser.add_argument("--db", required=True, choices=DATABASES)
    args = parser.parse_args(argv)
    print(f"Question: {args.question}  (database: {args.db})\nStarting the MCP server and the LLM…", flush=True)
    result = asyncio.run(run_tool_agent(args.question, args.db, on_step=print_step))
    print("\n" + "=" * 70)
    print(f"Tools called by the LLM ({len(result['tool_calls'])}): " + " → ".join(c["tool"] for c in result["tool_calls"]))
    if result["error"]:
        print(f"Stopped: {result['error']}")
    print(f"\nAnswer:\n{result['answer'] or '(no answer)'}")


if __name__ == "__main__":
    main()
