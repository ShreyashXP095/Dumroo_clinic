"""
api.py — FastAPI application. Aggregate-only endpoints; no individual records returned.
Start: uvicorn pipeline.api:app --reload
Database path is resolved from OUTPUT_DIR env var or defaults to ./output/clinical.duckdb.
"""

import os
from pathlib import Path
from typing import Optional

import duckdb
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse

from pipeline.query import cohort_count, research_question, _safe

# Resolve DB path from environment or default
_DB_PATH = Path(os.environ.get("OUTPUT_DIR", "output")) / "clinical.duckdb"

app = FastAPI(
    title="Mini Clinical Data Platform",
    version="0.1.0",
    description=(
        "Aggregate-only query API over de-identified synthetic clinical data. "
        "No individual patient records are ever returned. "
        "Counts below 10 are suppressed."
    ),
)


def _get_con() -> duckdb.DuckDBPyConnection:
    if not _DB_PATH.exists():
        raise HTTPException(
            status_code=503,
            detail=f"Database not found at {_DB_PATH}. Run the pipeline first.",
        )
    return duckdb.connect(str(_DB_PATH), read_only=True)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/health", summary="Health check")
def health():
    """Returns ok if the API is reachable."""
    db_ready = _DB_PATH.exists()
    return {"status": "ok", "db_ready": db_ready}


@app.get(
    "/research-question",
    summary="Answer the hackathon research question",
    description=(
        "How many patients aged ≥18 when they started metformin, "
        "with type 2 diabetes (SNOMED 44054006), had at least one "
        "HbA1c > 5.7% (LOINC 4548-4) strictly after their first metformin date? "
        "Result is suppressed if count < 10."
    ),
)
def get_research_question():
    con = _get_con()
    try:
        return research_question(con)
    finally:
        con.close()


@app.get(
    "/cohort/count",
    summary="Count patients matching aggregate filters",
    description=(
        "Returns the count of distinct patients matching the given filters. "
        "All filters are optional but at least one must be provided. "
        "Counts below 10 are suppressed to prevent singling out."
    ),
)
def get_cohort_count(
    snomed_code:  Optional[str]   = Query(None, description="SNOMED CT diagnosis code"),
    drug_name:    Optional[str]   = Query(None, description="Generic drug name (e.g. 'metformin')"),
    rxnorm_code:  Optional[str]   = Query(None, description="RxNorm medication code"),
    loinc_code:   Optional[str]   = Query(None, description="LOINC observation code (e.g. '4548-4')"),
    loinc_op:     Optional[str]   = Query(">",  description="Comparison operator: >, >=, <, <=, ="),
    loinc_value:  Optional[float] = Query(None, description="Numeric threshold for LOINC filter"),
):
    # Require at least one filter
    if not any([snomed_code, drug_name, rxnorm_code, loinc_code]):
        raise HTTPException(
            status_code=400,
            detail="At least one filter (snomed_code, drug_name, rxnorm_code, loinc_code) is required.",
        )

    # Validate operator
    if loinc_op not in (">", ">=", "<", "<=", "="):
        raise HTTPException(status_code=400, detail=f"Invalid loinc_op: {loinc_op!r}")

    # Reject SQL-injection attempts
    for name, val in [("snomed_code", snomed_code), ("drug_name", drug_name),
                      ("rxnorm_code", rxnorm_code), ("loinc_code", loinc_code)]:
        if val:
            try:
                _safe(val)
            except ValueError:
                raise HTTPException(status_code=400, detail=f"Invalid value for {name}.")

    filters = {
        "snomed_code": snomed_code,
        "drug_name":   drug_name,
        "rxnorm_code": rxnorm_code,
        "loinc_code":  loinc_code,
        "loinc_op":    loinc_op,
        "loinc_value": loinc_value,
    }
    con = _get_con()
    try:
        return cohort_count(con, {k: v for k, v in filters.items() if v is not None})
    finally:
        con.close()
