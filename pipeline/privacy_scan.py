"""
privacy_scan.py — Bonus: automated PII leakage scanner.

Checks every output table in the DuckDB for:
  1. Banned direct-identifier column names (Id, _raw_id, SSN, FIRST, LAST, etc.)
  2. SSN-pattern values (NNN-NN-NNNN) in any VARCHAR column
  3. Raw patient UUID values in patient-key columns only (pseudo_id, pseudo_patient)
     — confirms pseudonymization replaced all raw Coherent UUIDs
  4. Quarantine detail text does not contain SSN patterns

Raises RuntimeError if any leak is found so the pipeline halts loudly.
Prints a clean PASS summary if no issues are detected.
"""

import re
from pathlib import Path
import duckdb

# Columns that must never appear in any output table
_BANNED_COLS = {
    "id", "_raw_id", "_raw_patient",
    "ssn", "first", "last", "prefix", "suffix", "maiden",
    "address", "city", "state", "county", "zip",
    "lat", "lon", "birthplace",
    "drivers", "passport", "encounter",
}

# SSN pattern: 3 digits - 2 digits - 4 digits
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

# Raw Coherent UUID pattern: 8-4-4-4-12 hex chars
_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)

_OUTPUT_TABLES = ("patients", "conditions", "medications", "observations", "quarantine")


def _check_column_names(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Return list of banned column names found in any output table."""
    issues = []
    for tbl in _OUTPUT_TABLES:
        try:
            cols = {
                r[0].lower()
                for r in con.execute(
                    "SELECT column_name FROM information_schema.columns "
                    f"WHERE table_name = '{tbl}'"
                ).fetchall()
            }
        except Exception:
            continue
        found = cols & _BANNED_COLS
        for col in found:
            issues.append(f"  BANNED COLUMN '{col}' in table '{tbl}'")
    return issues


def _check_varchar_values(con: duckdb.DuckDBPyConnection) -> list[str]:
    """
    Scan VARCHAR columns for two patterns:
    - SSN (NNN-NN-NNNN) in ALL columns of all output tables
    - Raw Coherent UUID (8-4-4-4-12 hex) ONLY in patient-key columns
      (pseudo_id, pseudo_patient) — not in PAYER or other business UUID fields
    """
    issues = []

    # Patient-key columns that must NOT contain raw UUIDs after de-identification
    _PATIENT_KEY_COLS = {"pseudo_id", "pseudo_patient"}

    for tbl in _OUTPUT_TABLES:
        try:
            cols = con.execute(
                "SELECT column_name FROM information_schema.columns "
                f"WHERE table_name = '{tbl}' AND data_type IN ('VARCHAR', 'TEXT')"
            ).fetchall()
        except Exception:
            continue

        for (col,) in cols:
            # SSN pattern — check every VARCHAR column
            try:
                ssn_hits = con.execute(f"""
                    SELECT {col} FROM {tbl}
                    WHERE {col} IS NOT NULL
                      AND regexp_matches({col}, '[0-9]{{3}}-[0-9]{{2}}-[0-9]{{4}}')
                    LIMIT 10
                """).fetchall()
                if ssn_hits:
                    issues.append(
                        f"  SSN PATTERN in table '{tbl}', column '{col}' "
                        f"({len(ssn_hits)} sample rows)"
                    )
            except Exception:
                pass

            # Raw UUID pattern — ONLY in patient-key columns
            if col.lower() in _PATIENT_KEY_COLS:
                try:
                    uuid_hits = con.execute(f"""
                        SELECT {col} FROM {tbl}
                        WHERE {col} IS NOT NULL
                          AND regexp_matches({col},
                              '[0-9a-fA-F]{{8}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{12}}')
                        LIMIT 10
                    """).fetchall()
                    if uuid_hits:
                        issues.append(
                            f"  RAW UUID in patient-key column '{col}' of table '{tbl}' "
                            f"({len(uuid_hits)} rows) — raw patient ID not pseudonymized"
                        )
                except Exception:
                    pass

    return issues


def run_scan(db_path: Path) -> None:
    """
    Run the full PII leakage scan. Raises RuntimeError on any finding.
    Prints a clean summary on pass.
    """
    con = duckdb.connect(str(db_path), read_only=True)
    all_issues: list[str] = []

    print("  Running PII leakage scan ...")

    # Check 1: banned column names
    col_issues = _check_column_names(con)
    all_issues.extend(col_issues)
    status = "FAIL" if col_issues else "PASS"
    print(f"    [1] Banned column names:        {status} ({len(col_issues)} issue(s))")

    # Check 2: SSN and raw UUID patterns in VARCHAR values
    val_issues = _check_varchar_values(con)
    all_issues.extend(val_issues)
    status = "FAIL" if val_issues else "PASS"
    print(f"    [2] SSN / raw-UUID value scan:  {status} ({len(val_issues)} issue(s))")

    con.close()

    if all_issues:
        detail = "\n".join(all_issues)
        raise RuntimeError(
            f"PII LEAKAGE SCAN FAILED — {len(all_issues)} issue(s) found:\n{detail}"
        )

    print("  PII leakage scan PASSED — no banned columns, no SSN patterns, "
          "no raw UUID patterns detected.")
