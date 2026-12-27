"""
deidentify.py — Step 3: Privacy & de-identification.
- Drops all direct identifiers from patients table
- Replaces _raw_id across all 4 tables with stable HMAC-SHA256 pseudonym
- Drops ENCOUNTER column in conditions, medications, observations
- Zero PII leaks in any output table
Strategy: build pseudonym map in Python, bulk-insert into a temp DuckDB table,
then do all replacements via SQL JOINs (no Python-side row iteration for large tables).
"""

import hashlib
import hmac
from pathlib import Path

import duckdb


def _make_pseudonym(raw_id: str, salt: str) -> str:
    """HMAC-SHA256 of raw_id with salt → first 16 hex chars. Stable and one-way."""
    return hmac.new(
        salt.encode("utf-8"),
        raw_id.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:16]


def run_deidentify(db_path: Path, salt: str) -> None:
    """Replace raw patient IDs with pseudonyms; drop all direct identifiers."""
    con = duckdb.connect(str(db_path))

    # ── Build pseudonym map in Python, load into DuckDB ──────────
    raw_ids = [r[0] for r in con.execute(
        "SELECT _raw_id FROM patients WHERE _raw_id IS NOT NULL"
    ).fetchall()]

    pseudo_map = [(rid, _make_pseudonym(rid, salt)) for rid in raw_ids]
    print(f"  Built pseudonym map for {len(pseudo_map):,} patients.")

    con.execute("""
        CREATE TEMP TABLE pseudo_map (
            raw_id    VARCHAR PRIMARY KEY,
            pseudo_id VARCHAR NOT NULL
        )
    """)
    con.executemany("INSERT INTO pseudo_map VALUES (?, ?)", pseudo_map)

    # ── patients: rebuild without PII columns ─────────────────────
    con.execute("""
        CREATE TABLE patients_new AS
        SELECT
            pm.pseudo_id,
            p.BIRTHDATE,
            p.DEATHDATE,
            p.MARITAL,
            p.RACE,
            p.ETHNICITY,
            p.GENDER,
            p.HEALTHCARE_EXPENSES,
            p.HEALTHCARE_COVERAGE
        FROM patients p
        JOIN pseudo_map pm ON pm.raw_id = p._raw_id
    """)
    con.execute("DROP TABLE patients")
    con.execute("ALTER TABLE patients_new RENAME TO patients")
    p_count = con.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    print(f"  patients: {p_count:,} rows — PII dropped, pseudo_id applied.")

    # ── conditions: replace _raw_patient, drop ENCOUNTER ─────────
    con.execute("""
        CREATE TABLE conditions_new AS
        SELECT pm.pseudo_id AS pseudo_patient, c.START, c.STOP, c.CODE, c.DESCRIPTION
        FROM conditions c
        JOIN pseudo_map pm ON pm.raw_id = c._raw_patient
    """)
    con.execute("DROP TABLE conditions")
    con.execute("ALTER TABLE conditions_new RENAME TO conditions")
    c_count = con.execute("SELECT COUNT(*) FROM conditions").fetchone()[0]
    print(f"  conditions: {c_count:,} rows — pseudo_patient applied, ENCOUNTER dropped.")

    # ── medications: replace _raw_patient, drop ENCOUNTER ─────────
    con.execute("""
        CREATE TABLE medications_new AS
        SELECT
            pm.pseudo_id AS pseudo_patient,
            m.START, m.STOP, m.CODE, m.DESCRIPTION,
            m.PAYER, m.BASE_COST, m.PAYER_COVERAGE,
            m.DISPENSES, m.TOTALCOST, m.REASONCODE, m.REASONDESCRIPTION
        FROM medications m
        JOIN pseudo_map pm ON pm.raw_id = m._raw_patient
    """)
    con.execute("DROP TABLE medications")
    con.execute("ALTER TABLE medications_new RENAME TO medications")
    m_count = con.execute("SELECT COUNT(*) FROM medications").fetchone()[0]
    print(f"  medications: {m_count:,} rows — pseudo_patient applied, ENCOUNTER dropped.")

    # ── observations: replace _raw_patient, drop ENCOUNTER ────────
    con.execute("""
        CREATE TABLE observations_new AS
        SELECT
            pm.pseudo_id AS pseudo_patient,
            o.DATE, o.CODE, o.DESCRIPTION, o.VALUE, o.UNITS, o.TYPE
        FROM observations o
        JOIN pseudo_map pm ON pm.raw_id = o._raw_patient
    """)
    con.execute("DROP TABLE observations")
    con.execute("ALTER TABLE observations_new RENAME TO observations")
    o_count = con.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    print(f"  observations: {o_count:,} rows — pseudo_patient applied, ENCOUNTER dropped.")

    # ── Verify no PII columns remain in any table ─────────────────
    banned = {"_raw_id", "_raw_patient", "ssn", "first", "last",
              "address", "birthplace", "drivers", "passport",
              "id", "encounter"}
    for tbl in ("patients", "conditions", "medications", "observations"):
        cols = {r[0].lower() for r in con.execute(
            f"SELECT column_name FROM information_schema.columns WHERE table_name='{tbl}'"
        ).fetchall()}
        found = cols & banned
        if found:
            raise RuntimeError(f"PII columns still present in {tbl}: {found}")
    print("  PII column check passed — no direct identifier columns remain.")

    con.close()
    print("  De-identification complete.")
