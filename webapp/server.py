"""The InsightIQ backend (FastAPI).

  GET /                       the web app (static files in webapp/static)
  GET /api/health             connection health: Qdrant, LLM, the three databases
  GET /api/schema/{db_id}     the REAL schema (tables, columns, types, relationships) read from SQLite
  GET /api/ask/stream         ask a question; Server-Sent Events: one event per pipeline stage, then the result
  GET /api/history            recent questions (application database)
  GET /api/stats              dashboard numbers: domain distribution, success rate, insights
"""
import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from agent.graph import MAX_ATTEMPTS, build_graph
from data_engineering import data_api
from data_engineering.config import COLLECTION_NAME, DATABASES
from webapp import insights
from webapp.history import History

STATIC = Path(__file__).parent / "static"
MAX_QUESTION = 1000


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def create_app(llm=None, history_path=None):
    load_dotenv()
    app = FastAPI(title="InsightIQ")
    history = History(history_path)
    state = {"llm": llm}

    def get_llm_once():
        if state["llm"] is None:
            from agent.llm import get_llm
            state["llm"] = get_llm()
        return state["llm"]

    # ---------------- health ----------------
    @app.get("/api/health")
    def health():
        qdrant = {"ok": False, "collection": COLLECTION_NAME, "points": 0, "error": None}
        counts = {}
        try:
            client = data_api.get_client()
            qdrant["points"] = client.count(collection_name=COLLECTION_NAME, exact=True).count
            for db_id in DATABASES:
                counts[db_id] = client.count(collection_name=COLLECTION_NAME, count_filter=data_api._only(db_id),
                                             exact=True).count
            qdrant["ok"] = True
        except Exception as error:
            qdrant["error"] = " ".join(str(error).split())[:160]
        databases = []
        for db_id in DATABASES:
            item = {"id": db_id, "label": insights.label(db_id), "description": insights.DESCRIPTIONS.get(db_id, ""),
                    "ok": False, "tables": 0, "columns": 0, "rows": 0, "documents": counts.get(db_id), "error": None}
            try:
                tables = insights.get_schema(db_id)["tables"]
                item.update(ok=True, tables=len(tables), columns=sum(len(t["columns"]) for t in tables),
                            rows=sum(t["rows"] for t in tables))
            except Exception as error:
                item["error"] = " ".join(str(error).split())[:160]
            databases.append(item)
        model = os.getenv("LLM_MODEL")
        return {"qdrant": qdrant, "llm": {"configured": bool(model), "model": model}, "databases": databases}

    # ---------------- schema ----------------
    @app.get("/api/schema/{db_id}")
    def schema(db_id: str):
        if db_id not in DATABASES:
            raise HTTPException(404, f"Unknown database: {db_id}")
        try:
            return {"id": db_id, "label": insights.label(db_id), **insights.get_schema(db_id)}
        except Exception as error:
            raise HTTPException(503, f"Schema not loaded: {' '.join(str(error).split())[:160]}")

    # ---------------- history and stats ----------------
    @app.get("/api/history")
    def recent(limit: int = Query(20, ge=1, le=100)):
        return {"items": history.recent(limit)}

    @app.get("/api/stats")
    def stats():
        return history.stats()

    # ---------------- ask ----------------
    def pipeline(question, selected, rerank):
        started = last = time.perf_counter()
        stage_ms = {}

        def lap(stage):
            nonlocal last
            now = time.perf_counter()
            stage_ms[stage] = stage_ms.get(stage, 0) + round((now - last) * 1000)
            last = now
            return stage_ms[stage]

        record = {"question": question, "selected": selected, "status": "failed"}
        try:
            # 1. understanding the question
            question = " ".join(question.split())[:MAX_QUESTION]
            record["question"] = question
            yield sse("stage", {"id": 1, "status": "done", "ms": lap(1), "detail": {"question": question}})

            # 2. which domain?
            yield sse("stage", {"id": 2, "status": "running"})
            if selected == "all":
                routing = insights.route_database(question)
                if routing is None:
                    raise RuntimeError("No table descriptions found in Qdrant. Run the indexing step first.")
                db_id = routing["db_id"]
                detail = {"mode": "auto", "confidence": routing["confidence"], "ranking": routing["ranking"]}
            else:
                db_id, routing, detail = selected, None, {"mode": "selected"}
            detail.update(db_id=db_id, domain=insights.label(db_id))
            record.update(db_id=db_id, confidence=routing["confidence"] if routing else None)
            yield sse("stage", {"id": 2, "status": "done", "ms": lap(2), "detail": detail})

            # 3-8. the LangGraph agent, streamed node by node
            graph = build_graph(get_llm_once(), {"rerank": rerank}, explain=True)
            yield sse("stage", {"id": 3, "status": "running"})
            final, profile = {}, None
            for update in graph.stream({"question": question, "db_id": db_id, "evidence": ""},
                                       stream_mode="updates"):
                for node, values in update.items():
                    final.update(values)
                    attempt = final.get("attempts", 0)
                    failed = bool(values.get("error"))
                    will_retry = failed and attempt < MAX_ATTEMPTS
                    if node == "retrieve":
                        tables = [{"table": h["table"], "via": h.get("via", "vector"),
                                   "relevance": h.get("vector_score"), "source": h.get("source"),
                                   "columns": insights.columns_of(db_id, h["table"])} for h in values["tables"]]
                        yield sse("stage", {"id": 3, "status": "done", "ms": lap(3), "detail": {"tables": tables}})
                        yield sse("stage", {"id": 4, "status": "running"})
                    elif node == "generate_sql":
                        yield sse("stage", {"id": 4, "status": "done", "ms": lap(4),
                                            "detail": {"attempt": attempt, "sql": values["sql"]}})
                        yield sse("stage", {"id": 5, "status": "running"})
                    elif node == "validate":
                        if failed:
                            yield sse("stage", {"id": 5, "status": "error", "ms": lap(5),
                                                "detail": {"attempt": attempt, "error": values["error"],
                                                           "will_retry": will_retry}})
                            if will_retry:
                                yield sse("stage", {"id": 4, "status": "running", "detail": {"attempt": attempt + 1}})
                        else:
                            yield sse("stage", {"id": 5, "status": "done", "ms": lap(5),
                                                "detail": {"attempt": attempt, "rule": "one read-only SELECT"}})
                            yield sse("stage", {"id": 6, "status": "running"})
                    elif node == "execute":
                        if failed:
                            yield sse("stage", {"id": 6, "status": "error", "ms": lap(6),
                                                "detail": {"attempt": attempt, "error": values["error"],
                                                           "will_retry": will_retry}})
                            if will_retry:
                                yield sse("stage", {"id": 4, "status": "running", "detail": {"attempt": attempt + 1}})
                        else:
                            yield sse("stage", {"id": 6, "status": "done", "ms": lap(6),
                                                "detail": {"rows": len(values["rows"]),
                                                           "truncated": values["truncated"]}})
                            # 7. analysing the results (profile: KPIs + chart that fits the data)
                            profile = insights.profile_result(values["columns"], values["rows"])
                            yield sse("stage", {"id": 7, "status": "done", "ms": lap(7),
                                                "detail": {"columns": len(values["columns"]),
                                                           "kpis": len(profile["kpis"]),
                                                           "chart": profile["chart"]["type"]}})
                            yield sse("stage", {"id": 8, "status": "running"})
                    elif node == "answer":
                        if final.get("error"):
                            yield sse("stage", {"id": 7, "status": "skipped"})
                            yield sse("stage", {"id": 8, "status": "error", "ms": lap(8),
                                                "detail": {"message": values["answer"]}})
                        else:
                            yield sse("stage", {"id": 8, "status": "done", "ms": lap(8),
                                                "detail": {"chart": profile["chart"]["type"]}})

            ok = not final.get("error") and bool(final.get("sql"))
            seconds = round(time.perf_counter() - started, 2)
            result = {
                "question": question, "status": "success" if ok else "failed", "seconds": seconds,
                "stage_ms": stage_ms, "attempts": final.get("attempts"), "answer": final.get("answer"),
                "domain": {"id": db_id, "label": insights.label(db_id), **detail},
                "sql": final.get("sql"), "columns": final.get("columns") or [], "rows": final.get("rows") or [],
                "truncated": bool(final.get("truncated")), "failures": final.get("failures") or [],
                "kpis": profile["kpis"] if ok and profile else [], "chart": profile["chart"] if ok and profile else {"type": "none"},
                "tables": [{"table": h["table"], "via": h.get("via", "vector"), "relevance": h.get("vector_score"),
                            "source": h.get("source"), "columns": insights.columns_of(db_id, h["table"])}
                           for h in final.get("tables", [])],
                "sources": final.get("sources") or []}
            record.update(status=result["status"], answer=result["answer"], sql=result["sql"],
                          row_count=len(result["rows"]), attempts=result["attempts"], seconds=seconds,
                          tables=[t["table"] for t in result["tables"]])
            result["id"] = history.add(record)
            yield sse("result", result)
        except Exception as error:                       # Qdrant down, LLM error, rate limit, ...
            message = " ".join(str(error).split())[:300]
            record.update(answer=message, seconds=round(time.perf_counter() - started, 2))
            history.add(record)
            yield sse("failure", {"message": message, "hint": "Is Qdrant running (docker compose up -d) and the LLM "
                                                              "key set in .env? A rate-limit error means waiting a little."})

    @app.get("/api/ask/stream")
    def ask(question: str = Query(..., min_length=3, max_length=MAX_QUESTION), db: str = "all",
            rerank: bool = False):
        if db != "all" and db not in DATABASES:
            raise HTTPException(400, f"Unknown database: {db}")
        return StreamingResponse(pipeline(question, db, rerank), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ---------------- the web app ----------------
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    return app


app = create_app()
