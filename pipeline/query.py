"""
query.py — Step 4: Aggregate-only cohort queries and research question.
Never returns individual patient records.
"""

# Stub — implemented in Phase 6
import duckdb


def research_question(con: duckdb.DuckDBPyConnection) -> dict:
    raise NotImplementedError("Phase 6: query logic not yet implemented.")


def cohort_count(con: duckdb.DuckDBPyConnection, filters: dict) -> dict:
    raise NotImplementedError("Phase 6: cohort count not yet implemented.")
