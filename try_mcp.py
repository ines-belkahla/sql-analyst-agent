"""Connect to our MCP server like any MCP client would: list the tools, then call two of them."""
import asyncio
import os
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

START = time.time()


def say(text):
    print(f"[{time.time() - START:5.1f}s] {text}", flush=True)


async def step(label, coro, timeout=180):
    say(label + " ...")
    result = await asyncio.wait_for(coro, timeout)
    say(label + " done")
    return result


async def main():
    server = StdioServerParameters(command=sys.executable, args=["mcp_server.py"],
                                   env={**os.environ, "PYTHONUNBUFFERED": "1"})
    say("starting the MCP server")
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await step("handshake (the server loads PyTorch, can take a minute)", session.initialize())

            tools = await step("listing tools", session.list_tools())
            print("Tools:", [t.name for t in tools.tools], flush=True)

            result = await step("run_sql (no AI model needed)", session.call_tool("run_sql", {
                "db_id": "formula_1",
                "sql": "SELECT forename, surname FROM drivers WHERE nationality = 'British' LIMIT 5"}))
            print("run_sql ->", result.content[0].text, flush=True)

            found = await step("find_tables (first time: loads the embedding model, needs Qdrant)",
                               session.call_tool("find_tables", {"question": "Which drivers are British?",
                                                                 "db_id": "formula_1"}))
            print("find_tables ->", found.content[0].text[:400], "...", flush=True)


asyncio.run(main())