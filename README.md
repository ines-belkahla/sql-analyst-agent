# Conversational SQL Analyst

A manager asks a business question in plain language. The system finds the relevant tables
(RAG), writes SQL, runs it read-only, and answers with a table, a chart, an explanation and its
sources.

**Team:** Ines Belkahla (A: data and retrieval), Ouissem Weslati, Sarra Ben Bettaieb (B: agent, C: interface).
**Data:** 3 databases of [BIRD Mini-Dev](https://github.com/bird-bench/mini_dev) (CC BY-SA 4.0):
`financial`, `formula_1`, `student_club`.

## Required features and where they are

| Requirement | Where |
| --- | --- |
| Document management: RAG | `processing/clean.py` builds one document per table, `retrieval/index.py` embeds them in Qdrant, `data_api.py` retrieves them |
| Document management: metadata | every document has `db_id`, `table`, `source` and a content `hash` (used to skip unchanged documents) |
| Document management: citation | every answer lists the source files of the tables its SQL used |
| Document management: documentation | this README, `DATA_API.md`, `data/processed/cleaning_report.json` |
| Tool calling / MCP | `mcp_server.py` publishes the tools over MCP; `agent/tool_agent.py` is an agent whose LLM calls them itself |
| Framework | LangChain (`langchain-qdrant`, `langchain-huggingface`, `init_chat_model`, `create_agent`) and LangGraph (`agent/graph.py`) |
| Benchmarking: retrieval | `evaluation/retrieval/eval_retrieval.py`: Recall@k, Precision@k, MRR |
| Benchmarking: generation | `evaluation/generation/eval_execution.py` (execution accuracy) and `eval_faithfulness.py` (numeric grounding, RAGAS) |
| Web interface | `webapp/` (InsightIQ, FastAPI) and `streamlit_app.py` |

## Project layout

```
data_engineering/
  config.py               settings: the 3 databases, paths, Qdrant, models
  select_subset.py        step 0: keep our 3 databases from the BIRD download
  processing/clean.py     step 1: clean descriptions, one document per table
  retrieval/index.py      step 2: store the documents in Qdrant
  retrieval/rerank.py     cross-encoder reranker
  retrieval/fk_expand.py  add the tables that link the retrieved ones (foreign keys)
  data_api.py             what the agent imports (see DATA_API.md)
agent/
  graph.py                agent 1: the fixed LangGraph pipeline (retrieve -> SQL -> validate -> execute -> answer)
  tool_agent.py           agent 2: tool calling, the LLM chooses which MCP tools to call
  sql_tools.py            SQL check (one read-only SELECT), read-only execution with limits, real DDL
  prompts.py              the prompts
  llm.py                  the LLM chosen by LLM_MODEL in .env
mcp_server.py             MCP server: the tools, usable by any MCP client
try_mcp.py                small MCP client: lists the tools and calls two of them
evaluation/               datasets, retrieval and generation benchmarks, results
webapp/                   InsightIQ web app (FastAPI + static front end)
streamlit_app.py          simpler demo interface
tests/                    offline tests (no Docker, no internet, no API key)
docker-compose.yml        Qdrant
dvc.yaml                  the data pipeline
```

## Setup (once) — Python 3.11

```bash
git clone https://github.com/ines-belkahla/sql-analyst-agent.git
cd sql-analyst-agent
py -3.11 -m venv vtest                 # Linux/macOS: python3.11 -m venv vtest
source vtest/Scripts/activate          # Linux/macOS: source vtest/bin/activate  (in every new terminal)
pip install -r requirements.txt
python -m pytest -q                    # all tests should pass
```

### The LLM

The model is set in `.env` (never committed). Copy the example and fill it in:

```bash
cp .env.example .env
```

```dotenv
LLM_MODEL=groq:openai/gpt-oss-120b
GROQ_API_KEY=gsk_...
# optional, for gpt-oss models: low | medium | high
LLM_REASONING_EFFORT=low
```

Any provider supported by LangChain's `init_chat_model` works; install its package and set its key:

| `LLM_MODEL` | Package | Key |
| --- | --- | --- |
| `groq:openai/gpt-oss-120b` | `langchain-groq` | `GROQ_API_KEY` (free tier at console.groq.com) |
| `openai:gpt-4o-mini` | `langchain-openai` | `OPENAI_API_KEY` (paid) |
| `google_genai:gemini-2.5-flash` | `langchain-google-genai` | `GOOGLE_API_KEY` |

The tool-calling agent needs a model that supports tool calling (all three above do).

### The data (DagsHub)

Connect to DagsHub with **your own** username and token (DagsHub > avatar > Your Settings > Tokens):

```bash
dvc remote modify origin --local auth basic
dvc remote modify origin --local user <your-dagshub-username>
dvc remote modify origin --local password <your-dagshub-token>
```

```bash
dvc pull                                       # data/raw, data/processed
docker compose up -d                           # Qdrant (Docker Desktop must be running)
python -m data_engineering.retrieval.index     # documents -> Qdrant, a few seconds
```

Qdrant's dashboard: http://localhost:6333/dashboard

## How the data part works

```
BIRD download ─► select_subset ─► data/raw (3 databases + their questions)        [DVC]
                                    │
                                    ├─► clean ─► data/processed/documents.jsonl    [DVC]
                                    │            one document per table, from BIRD's
                                    │            descriptions, Czech values translated
                                    │
                                    └─► build_eval_set ─► data/questions/dev|eval  [Git]

documents.jsonl ─► index ─► Qdrant (Docker) ─► data_api.py ─► the agents
                                                    └─► eval_retrieval: Recall@k, Precision@k, MRR
```

After editing the cleaning code or the list of databases:

```bash
dvc repro clean build_eval_set
python -m data_engineering.retrieval.index
dvc repro eval_retrieval
dvc metrics show
dvc push
git add <the files you changed>
git commit -m "Describe the change"
git push
```

Teammates then run `git pull`, `dvc pull` and the index command.

## Agent 1: the fixed pipeline (LangGraph)

```
question ─► retrieve ─► generate_sql ─► validate ─► execute ─► answer (text + table + sources)
            (Qdrant,     (LLM, real DDL   (sqlglot:   (SQLite    ▲
            fk tables)    + descriptions)  1 SELECT)    read-only)│
                              ▲                │           │
                              └──── retry (max 3) with the error ┘
```

```bash
python -m agent "How many accounts get a monthly statement?" --db financial
python -m agent "Which drivers are British?" --db formula_1 --rerank
python -m agent.trace "Which drivers are British?" --db formula_1    # every step, and the graph as Mermaid
```

## Tool calling and MCP

### The MCP server

`mcp_server.py` publishes the agent's functions as MCP tools, so any MCP client can discover and call them:

| MCP tool | Built on | Returns |
| --- | --- | --- |
| `find_tables` | Qdrant search + foreign-key tables | relevant tables, their source files and scores |
| `table_ddl` | SQLite schema | real `CREATE TABLE` statements and 3 sample rows |
| `run_sql` | sqlglot check + read-only SQLite | rows (200 max, 10 s limit) or the error |
| `databases` | project settings | the 3 databases |
| `ask` | agent 1 | answer, SQL, rows and sources |

Try it (Qdrant running):

```bash
python try_mcp.py                                                        # a small client: lists the tools, calls run_sql and find_tables
npx @modelcontextprotocol/inspector vtest/Scripts/python.exe mcp_server.py   # the MCP Inspector in the browser (needs Node.js)
```

The server writes its debug messages to `mcp_server.log`: an MCP server must keep its output streams quiet.

### Agent 2: the LLM calls the tools itself

`agent/tool_agent.py` starts the MCP server, loads its tools with `langchain-mcp-adapters`, and gives them to the LLM
(`create_agent`). No code fixes the order: the LLM decides which tool to call, reads the result, retries after an SQL
error, and answers when it has the data.

```bash
python -m agent.tool_agent "Which drivers are British?" --db formula_1
```

```
→ the LLM calls find_tables(question='Which drivers are British?', db_id='formula_1')
← find_tables returned: {"table": "drivers", "source": "formula_1/database_description/drivers.csv", ...
→ the LLM calls table_ddl(db_id='formula_1', tables=['drivers'])
← table_ddl returned: CREATE TABLE drivers ( driverId INTEGER ..., nationality TEXT ...
→ the LLM calls run_sql(db_id='formula_1', sql="SELECT forename, surname FROM drivers WHERE nationality = 'British' ...")
← run_sql returned: {"columns": ["forename", "surname"], "rows": [["Lewis", "Hamilton"], ...
Tools called by the LLM (3): find_tables → table_ddl → run_sql
```

Safety is the same as in agent 1: `run_sql` only accepts one read-only `SELECT`, on a database opened read-only.

## Benchmarking

### Retrieval

```bash
python -m evaluation.retrieval.eval_retrieval --split dev                  # vector search
python -m evaluation.retrieval.eval_retrieval --split dev --rerank --fk    # + reranker + foreign-key tables
```

Recall@k (share of the needed tables found), Precision@k, MRR, and how many tables the LLM receives.
Results: `evaluation/results/retrieval_metrics_*.json`.

### Generation (execution accuracy)

```bash
python -m evaluation.generation.eval_execution --limit 12     # quick try
python -m evaluation.generation.eval_execution                # 4 variants x 116 dev questions (resumable)
python -m evaluation.generation.compare full top3_fk          # paired comparison with a sign test
```

Variants: `full` (whole schema, no RAG), `top3`, `top3_fk` (+ foreign-key tables), `top3_fk_rerank`.
A question is correct when the agent's SQL returns the same set of rows as the reference SQL.
Results: `evaluation/results/generation_metrics_<split>.json`. Use `--split eval` once, at the end.

### Faithfulness of the answers

```bash
python -m evaluation.generation.eval_faithfulness --from-tag v2b --n 20           # numeric grounding (free) + 1 LLM call per answer
python -m evaluation.generation.eval_faithfulness --from-tag v2b --n 20 --ragas   # + RAGAS faithfulness (LLM judge)
```

Numeric grounding: every number written in the answer must appear in the query result. RAGAS faithfulness: share of the
answer's statements supported by the SQL and its result. Results: `evaluation/results/faithfulness_*.json`.

## Web interface

```bash
docker compose up -d
python -m webapp                       # InsightIQ: http://127.0.0.1:8000
streamlit run streamlit_app.py         # simpler demo
```

InsightIQ opens on the AI Assistant: ask a question, watch each pipeline step live, then read the answer, the result
table, an automatic chart, the SQL and its sources. The Dashboard, Database Explorer and Query History pages are in the
side menu (the button next to "InsightIQ" hides it).

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `ModuleNotFoundError` | `source vtest/Scripts/activate`, then `pip install -r requirements.txt` |
| Connection refused on port 6333 | start Docker Desktop, then `docker compose up -d` |
| Search returns nothing | `python -m data_engineering.retrieval.index` |
| `dvc pull` gives 401 or 403 | redo the three `dvc remote modify ... --local` lines |
| `data/raw` missing | `dvc pull` |
| `requires the langchain-openai package` (or groq, google) | install the package that matches `LLM_MODEL` in `.env` |
| LLM error 401 | wrong key in `.env`; also check that no old key is set as a Windows environment variable |
| LLM error 404 `model_not_found` | the provider retired that model: choose a current one |
| LLM error 429 | no credit (OpenAI) or rate limit (Groq free tier): wait a minute or change provider |
| `No module named 'mcp.server.fastmcp'` | mcp 2.x is installed: `pip install "mcp[cli]<2"` |
| MCP Inspector says `"uv" is not recognized` | start it with the venv's Python: `npx @modelcontextprotocol/inspector vtest/Scripts/python.exe mcp_server.py` |
| MCP call hangs | read `mcp_server.log`; check that Qdrant is running |
