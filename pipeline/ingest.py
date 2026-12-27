"""
ingest.py — Step 1: Load all four CSVs into DuckDB, quarantine bad rows.
Uses DuckDB bulk CSV reader for speed, then validates in-database.
Every rejected row is recorded with a reason code. Never silently drops.
Asserts row-conservation invariant: raw = clean + quarantined.
"""

from pathlib import Path
import duckdb

# Columns that must stay as strings
_STR_COLS = "Id, PATIENT, CODE, ENCOUNTER, SSN, DRIVERS, PASSPORT, ZIP, REASONCODE, PAYER"

# ── Schema ────────────────────────────────────────────────────────────────────

SCHEMA_DDL = """
-- Clean tables (populated after validation)
CREATE TABLE IF NOT EXISTS patients (
    _raw_id             VARCHAR,   -- temporary; replaced in de-identify step
    BIRTHDATE           VARCHAR,   -- stored as text; parsed/validated below
    DEATHDATE           VARCHAR,
    MARITAL             VARCHAR,
    RACE                VARCHAR,
    ETHNICITY           VARCHAR,
    GENDER              VARCHAR,
    HEALTHCARE_EXPENSES DOUBLE,
    HEALTHCARE_COVERAGE DOUBLE
);

CREATE TABLE IF NOT EXISTS conditions (
    _raw_patient    VARCHAR,
    START           VARCHAR,
    STOP            VARCHAR,
    CODE            VARCHAR,
    DESCRIPTION     VARCHAR
);

CREATE TABLE IF NOT EXISTS medications (
    _raw_patient        VARCHAR,
    START               VARCHAR,
    STOP                VARCHAR,
    CODE                VARCHAR,
    DESCRIPTION         VARCHAR,
    PAYER               VARCHAR,
    BASE_COST           DOUBLE,
    PAYER_COVERAGE      DOUBLE,
    DISPENSES           INTEGER,
    TOTALCOST           DOUBLE,
    REASONCODE          VARCHAR,
    REASONDESCRIPTION   VARCHAR
);

CREATE TABLE IF NOT EXISTS observations (
    _raw_patient    VARCHAR,
    DATE            VARCHAR,
    CODE            VARCHAR,
    DESCRIPTION     VARCHAR,
    VALUE           VARCHAR,
    UNITS           VARCHAR,
    TYPE            VARCHAR
);

-- Quarantine: one row per rejected source row; zero PII
CREATE TABLE IF NOT EXISTS quarantine (
    source_table    VARCHAR NOT NULL,
    row_hash        VARCHAR NOT NULL,   -- sha256[:16] of row number + table
    reason_code     VARCHAR NOT NULL,
    detail          VARCHAR             -- non-PII context only
);
"""


# ── Date validation SQL helpers ───────────────────────────────────────────────

def _date_valid_expr(col: str) -> str:
    """SQL expression that returns TRUE if col is a parseable calendar date."""
    return f"(TRY_CAST(strptime(split_part({col}, 'T', 1), '%Y-%m-%d') AS DATE) IS NOT NULL)"


# ── Row-conservation assert ───────────────────────────────────────────────────

def _assert_conservation(con, table: str, raw: int) -> int:
    clean = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    q = con.execute(
        "SELECT COUNT(*) FROM quarantine WHERE source_table = ?", [table]
    ).fetchone()[0]
    if raw != clean + q:
        raise AssertionError(
            f"Row-conservation FAILED for {table}: "
            f"raw={raw}, clean={clean}, quarantined={q}, diff={raw - clean - q}"
        )
    return clean


# ── Quarantine helper: move rows from staging to quarantine table ──────────────

def _quarantine_rows(con, source_table: str, staging: str,
                     where_sql: str, reason_code: str, detail_expr: str) -> int:
    """Move matching rows from staging into quarantine. Returns count moved."""
    # Use row_number as a non-PII hash seed
    count = con.execute(
        f"SELECT COUNT(*) FROM {staging} WHERE {where_sql}"
    ).fetchone()[0]
    if count > 0:
        con.execute(f"""
            INSERT INTO quarantine
            SELECT
                '{source_table}',
                md5(CAST(rowid AS VARCHAR) || '{source_table}_{reason_code}'),
                '{reason_code}',
                {detail_expr}
            FROM {staging}
            WHERE {where_sql}
        """)
        con.execute(f"DELETE FROM {staging} WHERE {where_sql}")
    return count


# ── Main loader ───────────────────────────────────────────────────────────────

def run_ingestion(data_dir: Path, db_path: Path) -> None:
    """Bulk-load all four CSVs, validate, quarantine bad rows, assert conservation."""
    con = duckdb.connect(str(db_path))
    con.execute(SCHEMA_DDL)

    csv = {
        name: str(data_dir / f"{name}.csv")
        for name in ("patients", "conditions", "medications", "observations")
    }

    # ── PATIENTS ──────────────────────────────────────────────────
    print("  Loading patients.csv ...")
    con.execute(f"""
        CREATE TEMP TABLE stg_patients AS
        SELECT * FROM read_csv('{csv["patients"]}',
            all_varchar=true, header=true, ignore_errors=false)
    """)
    p_raw = con.execute("SELECT COUNT(*) FROM stg_patients").fetchone()[0]

    # Missing required keys
    _quarantine_rows(con, "patients", "stg_patients",
        "Id IS NULL OR trim(Id)='' OR BIRTHDATE IS NULL OR trim(BIRTHDATE)=''",
        "MISSING_REQUIRED_KEY", "'missing Id or BIRTHDATE'")

    # Invalid BIRTHDATE
    _quarantine_rows(con, "patients", "stg_patients",
        f"NOT {_date_valid_expr('BIRTHDATE')}",
        "INVALID_DATE", "'unparseable BIRTHDATE'")

    # Invalid DEATHDATE (only where non-blank)
    _quarantine_rows(con, "patients", "stg_patients",
        f"DEATHDATE IS NOT NULL AND trim(DEATHDATE)<>'' AND NOT {_date_valid_expr('DEATHDATE')}",
        "INVALID_DATE", "'unparseable DEATHDATE'")

    # DEATHDATE before BIRTHDATE
    _quarantine_rows(con, "patients", "stg_patients",
        f"DEATHDATE IS NOT NULL AND trim(DEATHDATE)<>'' AND "
        f"TRY_CAST(strptime(DEATHDATE,'%Y-%m-%d') AS DATE) < "
        f"TRY_CAST(strptime(BIRTHDATE,'%Y-%m-%d') AS DATE)",
        "IMPOSSIBLE_DATE_RANGE", "'DEATHDATE before BIRTHDATE'")

    con.execute("""
        INSERT INTO patients
        SELECT
            Id,
            BIRTHDATE,
            NULLIF(trim(DEATHDATE), ''),
            NULLIF(trim(MARITAL), ''),
            NULLIF(trim(RACE), ''),
            NULLIF(trim(ETHNICITY), ''),
            NULLIF(trim(GENDER), ''),
            TRY_CAST(HEALTHCARE_EXPENSES AS DOUBLE),
            TRY_CAST(HEALTHCARE_COVERAGE AS DOUBLE)
        FROM stg_patients
    """)
    p_clean = _assert_conservation(con, "patients", p_raw)
    p_q = p_raw - p_clean
    print(f"    patients:      raw={p_raw:,}  clean={p_clean:,}  quarantined={p_q}  ✓")

    # Build known-patient set for referential integrity checks
    known = str(data_dir / "patients.csv")  # used inline in SQL via stg_patients
    # We use the already-loaded clean table
    con.execute("CREATE TEMP TABLE known_patients AS SELECT _raw_id FROM patients")

    # ── CONDITIONS ────────────────────────────────────────────────
    print("  Loading conditions.csv ...")
    con.execute(f"""
        CREATE TEMP TABLE stg_conditions AS
        SELECT * FROM read_csv('{csv["conditions"]}',
            all_varchar=true, header=true, ignore_errors=false)
    """)
    c_raw = con.execute("SELECT COUNT(*) FROM stg_conditions").fetchone()[0]

    _quarantine_rows(con, "conditions", "stg_conditions",
        "PATIENT IS NULL OR trim(PATIENT)='' OR CODE IS NULL OR trim(CODE)='' "
        "OR START IS NULL OR trim(START)=''",
        "MISSING_REQUIRED_KEY", "'missing PATIENT, CODE, or START'")

    _quarantine_rows(con, "conditions", "stg_conditions",
        "NOT EXISTS (SELECT 1 FROM known_patients kp WHERE kp._raw_id = stg_conditions.PATIENT)",
        "ORPHAN_PATIENT", "'PATIENT not in patients'")

    _quarantine_rows(con, "conditions", "stg_conditions",
        f"NOT {_date_valid_expr('START')}",
        "INVALID_DATE", "'unparseable START'")

    _quarantine_rows(con, "conditions", "stg_conditions",
        f"STOP IS NOT NULL AND trim(STOP)<>'' AND NOT {_date_valid_expr('STOP')}",
        "INVALID_DATE", "'unparseable STOP'")

    _quarantine_rows(con, "conditions", "stg_conditions",
        f"STOP IS NOT NULL AND trim(STOP)<>'' AND "
        f"TRY_CAST(strptime(split_part(STOP,'T',1),'%Y-%m-%d') AS DATE) < "
        f"TRY_CAST(strptime(split_part(START,'T',1),'%Y-%m-%d') AS DATE)",
        "IMPOSSIBLE_DATE_RANGE", "'STOP before START'")

    con.execute("""
        INSERT INTO conditions
        SELECT PATIENT, START, NULLIF(trim(STOP),''), CODE, DESCRIPTION
        FROM stg_conditions
    """)
    c_clean = _assert_conservation(con, "conditions", c_raw)
    c_q = c_raw - c_clean
    print(f"    conditions:    raw={c_raw:,}  clean={c_clean:,}  quarantined={c_q}  ✓")

    # ── MEDICATIONS ───────────────────────────────────────────────
    print("  Loading medications.csv ...")
    con.execute(f"""
        CREATE TEMP TABLE stg_medications AS
        SELECT * FROM read_csv('{csv["medications"]}',
            all_varchar=true, header=true, ignore_errors=false)
    """)
    m_raw = con.execute("SELECT COUNT(*) FROM stg_medications").fetchone()[0]

    _quarantine_rows(con, "medications", "stg_medications",
        "PATIENT IS NULL OR trim(PATIENT)='' OR CODE IS NULL OR trim(CODE)='' "
        "OR START IS NULL OR trim(START)=''",
        "MISSING_REQUIRED_KEY", "'missing PATIENT, CODE, or START'")

    _quarantine_rows(con, "medications", "stg_medications",
        "NOT EXISTS (SELECT 1 FROM known_patients kp WHERE kp._raw_id = stg_medications.PATIENT)",
        "ORPHAN_PATIENT", "'PATIENT not in patients'")

    _quarantine_rows(con, "medications", "stg_medications",
        f"NOT {_date_valid_expr('START')}",
        "INVALID_DATE", "'unparseable START'")

    _quarantine_rows(con, "medications", "stg_medications",
        f"STOP IS NOT NULL AND trim(STOP)<>'' AND NOT {_date_valid_expr('STOP')}",
        "INVALID_DATE", "'unparseable STOP'")

    _quarantine_rows(con, "medications", "stg_medications",
        f"STOP IS NOT NULL AND trim(STOP)<>'' AND "
        f"TRY_CAST(strptime(split_part(STOP,'T',1),'%Y-%m-%d') AS DATE) < "
        f"TRY_CAST(strptime(split_part(START,'T',1),'%Y-%m-%d') AS DATE)",
        "IMPOSSIBLE_DATE_RANGE", "'STOP before START'")

    con.execute("""
        INSERT INTO medications
        SELECT
            PATIENT, START, NULLIF(trim(STOP),''),
            CODE, DESCRIPTION,
            NULLIF(trim(PAYER),''),
            TRY_CAST(BASE_COST AS DOUBLE),
            TRY_CAST(PAYER_COVERAGE AS DOUBLE),
            TRY_CAST(DISPENSES AS INTEGER),
            TRY_CAST(TOTALCOST AS DOUBLE),
            NULLIF(trim(REASONCODE),''),
            NULLIF(trim(REASONDESCRIPTION),'')
        FROM stg_medications
    """)
    m_clean = _assert_conservation(con, "medications", m_raw)
    m_q = m_raw - m_clean
    print(f"    medications:   raw={m_raw:,}  clean={m_clean:,}  quarantined={m_q}  ✓")

    # ── OBSERVATIONS ──────────────────────────────────────────────
    print("  Loading observations.csv ...")
    con.execute(f"""
        CREATE TEMP TABLE stg_observations AS
        SELECT * FROM read_csv('{csv["observations"]}',
            all_varchar=true, header=true, ignore_errors=false)
    """)
    o_raw = con.execute("SELECT COUNT(*) FROM stg_observations").fetchone()[0]

    _quarantine_rows(con, "observations", "stg_observations",
        "PATIENT IS NULL OR trim(PATIENT)='' OR CODE IS NULL OR trim(CODE)='' "
        "OR DATE IS NULL OR trim(DATE)='' OR VALUE IS NULL OR trim(VALUE)=''",
        "MISSING_REQUIRED_KEY", "'missing PATIENT, CODE, DATE, or VALUE'")

    _quarantine_rows(con, "observations", "stg_observations",
        "NOT EXISTS (SELECT 1 FROM known_patients kp WHERE kp._raw_id = stg_observations.PATIENT)",
        "ORPHAN_PATIENT", "'PATIENT not in patients'")

    _quarantine_rows(con, "observations", "stg_observations",
        f"NOT {_date_valid_expr('DATE')}",
        "INVALID_DATE", "'unparseable DATE'")

    # Non-numeric VALUE for numeric TYPE rows
    _quarantine_rows(con, "observations", "stg_observations",
        "lower(trim(TYPE))='numeric' AND TRY_CAST(VALUE AS DOUBLE) IS NULL",
        "NON_NUMERIC_VALUE", "'non-numeric VALUE for numeric TYPE'")

    con.execute("""
        INSERT INTO observations
        SELECT
            PATIENT, DATE, CODE, DESCRIPTION,
            VALUE,
            NULLIF(trim(UNITS),''),
            NULLIF(trim(TYPE),'')
        FROM stg_observations
    """)
    o_clean = _assert_conservation(con, "observations", o_raw)
    o_q = o_raw - o_clean
    print(f"    observations:  raw={o_raw:,}  clean={o_clean:,}  quarantined={o_q}  ✓")

    # ── Quarantine summary ────────────────────────────────────────
    print("\n  Quarantine summary (by table + reason):")
    summary = con.execute("""
        SELECT source_table, reason_code, COUNT(*) AS cnt
        FROM quarantine
        GROUP BY source_table, reason_code
        ORDER BY source_table, cnt DESC
    """).fetchall()
    if summary:
        for tbl, reason, cnt in summary:
            print(f"    {tbl:<16} {reason:<30} {cnt:,}")
    else:
        print("    (no rows quarantined)")

    total_q = con.execute("SELECT COUNT(*) FROM quarantine").fetchone()[0]
    total_clean = p_clean + c_clean + m_clean + o_clean
    print(f"\n  Total clean rows:      {total_clean:,}")
    print(f"  Total quarantined rows:{total_q:,}")

    con.close()
    print(f"\n  Ingestion complete. DB written to: {db_path}")
