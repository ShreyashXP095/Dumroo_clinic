"""
date_shift.py — Bonus: per-patient deterministic date shifting.

For each patient p, computes a stable integer offset delta_p in [-365, +365] days
seeded from the patient's pseudo_id (not the raw ID — de-identification must run first).

Offset derivation (deterministic, no randomness):
    seed  = int(sha256(pseudo_id.encode())[:8], 16)   # first 8 hex digits as uint
    delta = (seed % 731) - 365                        # maps [0,730] → [-365,+365]

All date columns across all four tables are shifted by the same delta_p per patient,
preserving all relative time differences within a patient's records.

The research question answer must be identical with shifting enabled vs. disabled.
This is verified by tests/test_date_shift.py.

Design note — why SHA256 of pseudo_id (not raw_id):
  Using pseudo_id keeps this stage fully independent of raw identifiers.
  The same pseudo_id will always produce the same delta_p on any run with the
  same salt, so the pipeline is reproducible.
"""

import hashlib
from pathlib import Path
import duckdb


def _compute_offset(pseudo_id: str) -> int:
    """Deterministic offset in [-365, +365] days from pseudo_id."""
    digest = hashlib.sha256(pseudo_id.encode("utf-8")).hexdigest()
    seed = int(digest[:8], 16)          # first 8 hex chars → uint32
    return (seed % 731) - 365           # maps to [-365, +365]


def run_date_shift(db_path: Path) -> None:
    """
    Shift every date column for each patient by their deterministic delta_p.
    Modifies the DB in-place. Must run after de-identify (needs pseudo_id).
    """
    con = duckdb.connect(str(db_path))

    # Build offset map: pseudo_id → delta_days
    pseudo_ids = [r[0] for r in con.execute(
        "SELECT pseudo_id FROM patients"
    ).fetchall()]

    offset_map = [(pid, _compute_offset(pid)) for pid in pseudo_ids]
    print(f"  Computed date offsets for {len(offset_map):,} patients.")

    # Load into temp table for SQL-side joins
    con.execute("""
        CREATE TEMP TABLE date_offsets (
            pseudo_id  VARCHAR PRIMARY KEY,
            delta_days INTEGER
        )
    """)
    con.executemany("INSERT INTO date_offsets VALUES (?, ?)", offset_map)

    # ── patients ─────────────────────────────────────────────────
    # Shift BIRTHDATE and DEATHDATE
    con.execute("""
        CREATE TABLE patients_shifted AS
        SELECT
            p.pseudo_id,
            CAST(CAST(p.BIRTHDATE AS DATE) + INTERVAL (d.delta_days) DAY AS VARCHAR) AS BIRTHDATE,
            CASE
                WHEN p.DEATHDATE IS NOT NULL
                THEN CAST(CAST(p.DEATHDATE AS DATE) + INTERVAL (d.delta_days) DAY AS VARCHAR)
                ELSE NULL
            END AS DEATHDATE,
            p.MARITAL, p.RACE, p.ETHNICITY, p.GENDER,
            p.HEALTHCARE_EXPENSES, p.HEALTHCARE_COVERAGE
        FROM patients p
        JOIN date_offsets d ON d.pseudo_id = p.pseudo_id
    """)
    con.execute("DROP TABLE patients")
    con.execute("ALTER TABLE patients_shifted RENAME TO patients")

    # ── conditions ───────────────────────────────────────────────
    con.execute("""
        CREATE TABLE conditions_shifted AS
        SELECT
            c.pseudo_patient,
            CAST(CAST(c.START AS DATE) + INTERVAL (d.delta_days) DAY AS VARCHAR) AS START,
            CASE
                WHEN c.STOP IS NOT NULL
                THEN CAST(CAST(c.STOP AS DATE) + INTERVAL (d.delta_days) DAY AS VARCHAR)
                ELSE NULL
            END AS STOP,
            c.CODE, c.DESCRIPTION
        FROM conditions c
        JOIN date_offsets d ON d.pseudo_id = c.pseudo_patient
    """)
    con.execute("DROP TABLE conditions")
    con.execute("ALTER TABLE conditions_shifted RENAME TO conditions")

    # ── medications ──────────────────────────────────────────────
    con.execute("""
        CREATE TABLE medications_shifted AS
        SELECT
            m.pseudo_patient,
            CAST(CAST(m.START AS DATE) + INTERVAL (d.delta_days) DAY AS VARCHAR) AS START,
            CASE
                WHEN m.STOP IS NOT NULL
                THEN CAST(CAST(m.STOP AS DATE) + INTERVAL (d.delta_days) DAY AS VARCHAR)
                ELSE NULL
            END AS STOP,
            m.CODE, m.DESCRIPTION, m.PAYER,
            m.BASE_COST, m.PAYER_COVERAGE, m.DISPENSES,
            m.TOTALCOST, m.REASONCODE, m.REASONDESCRIPTION
        FROM medications m
        JOIN date_offsets d ON d.pseudo_id = m.pseudo_patient
    """)
    con.execute("DROP TABLE medications")
    con.execute("ALTER TABLE medications_shifted RENAME TO medications")

    # ── observations ─────────────────────────────────────────────
    con.execute("""
        CREATE TABLE observations_shifted AS
        SELECT
            o.pseudo_patient,
            CAST(CAST(o.DATE AS DATE) + INTERVAL (d.delta_days) DAY AS VARCHAR) AS DATE,
            o.CODE, o.DESCRIPTION, o.VALUE, o.UNITS, o.TYPE
        FROM observations o
        JOIN date_offsets d ON d.pseudo_id = o.pseudo_patient
    """)
    con.execute("DROP TABLE observations")
    con.execute("ALTER TABLE observations_shifted RENAME TO observations")

    # ── Verify row counts unchanged ───────────────────────────────
    for tbl, expected in [
        ("patients",     len(offset_map)),
    ]:
        actual = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        if actual != expected:
            raise AssertionError(
                f"Date shift row count mismatch in {tbl}: expected {expected}, got {actual}"
            )

    # Sample offsets for transparency (no PII — pseudo_ids only)
    sample = con.execute(
        "SELECT pseudo_id, delta_days FROM date_offsets LIMIT 3"
    ).fetchall()
    print("  Sample offsets (pseudo_id[:8], delta_days):")
    for pid, delta in sample:
        print(f"    {pid[:8]}…  Δ={delta:+d} days")

    con.close()
    print("  Date shifting complete.")
