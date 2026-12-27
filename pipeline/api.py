"""
api.py — FastAPI application. Aggregate-only endpoints; no individual records.
Start: uvicorn pipeline.api:app --reload
"""

# Stub — implemented in Phase 6
from fastapi import FastAPI

app = FastAPI(title="Mini Clinical Data Platform", version="0.1.0")


@app.get("/health")
def health():
    return {"status": "ok"}
