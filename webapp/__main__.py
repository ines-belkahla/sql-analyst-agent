import uvicorn

if __name__ == "__main__":
    print("InsightIQ: http://127.0.0.1:8000  (Qdrant must be running: docker compose up -d)")
    uvicorn.run("webapp.server:app", host="127.0.0.1", port=8000)
