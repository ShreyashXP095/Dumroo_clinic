"""
normalize.py — Step 2: Normalization.
Rules applied (each with row-impact count):
  1. Dates/timestamps → YYYY-MM-DD calendar date (strip time, no TZ conversion)
  2. Medication DESCRIPTION containing 'metformin' → canonical name 'metformin'
  3. HbA1c (LOINC 4548-4) mmol/mol → % using NGSP formula
  4. HbA1c incompatible unit (not %, not mmol/mol) → quarantine INVALID_UNIT
  5. HbA1c blank unit on numeric rows → quarantine INVALID_UNIT
  6. Exact duplicate rows per table → quarantine EXACT_DUPLICATE
"""

from pathlib import Path
import duckdb

# NGSP(%) = 0.09148 * IFCC(mmol/mol) + 2.152
_NGSP_FORMULA = "0.09148 * CAST(VALUE AS DOUBLE) + 2.152"


def _report(label: str, count: int) -> None:
    print(f"    [{count:>8,}]  {label}")


def run_normalization(db_path: Path) -> None:
    con = duckdb.connect(str(db_path))
    print("\n  Normalization rule-impact report:")

    # ── Rule 1: Normalize date columns to YYYY-MM-DD ──────────────
    # patients: BIRTHDATE, DEATHDATE already YYYY-MM-DD from profiling
    # conditions: START, STOP already YYYY-MM-DD
    # medications: START, STOP are YYYY-MM-DDTHH:MM:SSZ → strip to date
    # observations: DATE is YYYY-MM-DDTHH:MM:SSZ → strip to date

    med_ts_count = con.execute(
        "SELECT COUNT(*) FROM medications WHERE START LIKE '%T%'"
    ).fetchone()[0]
    con.execute(
        "UPDATE medications SET START = split_part(START, 'T', 1) WHERE START LIKE '%T%'"
    )
    con.execute(
        "UPDATE medications SET STOP  = split_part(STOP,  'T', 1) WHERE STOP  LIKE '%T%'"
    )
    _report("medications START/STOP: stripped timestamp to calendar date", med_ts_count)

    obs_ts_count = con.execute(
        "SELECT COUNT(*) FROM observations WHERE DATE LIKE '%T%'"
    ).fetchone()[0]
    con.execute(
        "UPDATE observations SET DATE = split_part(DATE, 'T', 1) WHERE DATE LIKE '%T%'"
    )
    _report("observations DATE: stripped timestamp to calendar date", obs_ts_count)

    # ── Rule 2: Canonical metformin drug name ─────────────────────
    metformin_count = con.execute(
        "SELECT COUNT(*) FROM medications WHERE lower(DESCRIPTION) LIKE '%metformin%'"
    ).fetchone()[0]
    con.execute(
        "UPDATE medications SET DESCRIPTION = 'metformin' "
        "WHERE lower(DESCRIPTION) LIKE '%metformin%'"
    )
    _report("medications: normalized metformin description to 'metformin'", metformin_count)

    # ── Rule 3: HbA1c mmol/mol → % ───────────────────────────────
    mmol_count = con.execute(
        "SELECT COUNT(*) FROM observations "
        "WHERE CODE = '4548-4' AND lower(trim(UNITS)) = 'mmol/mol'"
    ).fetchone()[0]
    if mmol_count > 0:
        con.execute(f"""
            UPDATE observations
            SET VALUE = CAST(ROUND({_NGSP_FORMULA}, 4) AS VARCHAR),
                UNITS = '%'
            WHERE CODE = '4548-4' AND lower(trim(UNITS)) = 'mmol/mol'
        """)
    _report("observations HbA1c: converted mmol/mol → % (NGSP formula)", mmol_count)

    # ── Rule 4+5: HbA1c invalid/blank unit → quarantine ──────────
    # Quarantine rows where HbA1c unit is neither '%' nor blank-converted
    invalid_unit_count = con.execute(
        "SELECT COUNT(*) FROM observations "
        "WHERE CODE = '4548-4' "
        "AND (UNITS IS NULL OR lower(trim(UNITS)) NOT IN ('%', ''))"
        "AND lower(trim(UNITS)) <> '%'"
    ).fetchone()[0]

    # More precise: not '%' and not null/blank (blank already handled above)
    invalid_unit_count = con.execute("""
        SELECT COUNT(*) FROM observations
        WHERE CODE = '4548-4'
          AND UNITS IS NOT NULL
          AND trim(UNITS) <> ''
          AND lower(trim(UNITS)) <> '%'
    """).fetchone()[0]

    if invalid_unit_count > 0:
        con.execute("""
            INSERT INTO quarantine
            SELECT
                'observations',
                md5(_raw_patient || CODE || DATE || COALESCE(UNITS,'')),
                'INVALID_UNIT',
                'HbA1c row with incompatible unit'
            FROM observations
            WHERE CODE = '4548-4'
              AND UNITS IS NOT NULL
              AND trim(UNITS) <> ''
              AND lower(trim(UNITS)) <> '%'
        """)
        con.execute("""
            DELETE FROM observations
            WHERE CODE = '4548-4'
              AND UNITS IS NOT NULL
              AND trim(UNITS) <> ''
              AND lower(trim(UNITS)) <> '%'
        """)
    _report("observations HbA1c: quarantined incompatible unit rows", invalid_unit_count)

    # Blank unit on HbA1c numeric rows → quarantine
    blank_unit_hba1c = con.execute("""
        SELECT COUNT(*) FROM observations
        WHERE CODE = '4548-4'
          AND (UNITS IS NULL OR trim(UNITS) = '')
          AND TRY_CAST(VALUE AS DOUBLE) IS NOT NULL
    """).fetchone()[0]
    if blank_unit_hba1c > 0:
        con.execute("""
            INSERT INTO quarantine
            SELECT
                'observations',
                md5(_raw_patient || CODE || DATE || 'blank_unit'),
                'INVALID_UNIT',
                'HbA1c row with blank unit'
            FROM observations
            WHERE CODE = '4548-4'
              AND (UNITS IS NULL OR trim(UNITS) = '')
              AND TRY_CAST(VALUE AS DOUBLE) IS NOT NULL
        """)
        con.execute("""
            DELETE FROM observations
            WHERE CODE = '4548-4'
              AND (UNITS IS NULL OR trim(UNITS) = '')
              AND TRY_CAST(VALUE AS DOUBLE) IS NOT NULL
        """)
    _report("observations HbA1c: quarantined blank-unit numeric rows", blank_unit_hba1c)

    # ── Rule 6: Exact duplicates ──────────────────────────────────
    # patients: exact duplicate on Id
    p_dup = con.execute("""
        SELECT COUNT(*) FROM patients
        WHERE _raw_id IN (
            SELECT _raw_id FROM patients GROUP BY _raw_id HAVING COUNT(*) > 1
        )
    """).fetchone()[0]
    if p_dup > 0:
        con.execute("""
            INSERT INTO quarantine
            SELECT 'patients', md5(_raw_id || 'dup'), 'EXACT_DUPLICATE', 'duplicate patient Id'
            FROM (
                SELECT _raw_id, ROW_NUMBER() OVER (PARTITION BY _raw_id ORDER BY rowid) AS rn
                FROM patients
            ) t WHERE rn > 1
        """)
        con.execute("""
            DELETE FROM patients WHERE rowid IN (
                SELECT rowid FROM (
                    SELECT rowid, ROW_NUMBER() OVER (PARTITION BY _raw_id ORDER BY rowid) AS rn
                    FROM patients
                ) t WHERE rn > 1
            )
        """)
    _report("patients: removed exact duplicates (same Id)", p_dup)

    # conditions: exact duplicate on (PATIENT, CODE, START)
    c_dup = con.execute("""
        SELECT COUNT(*) - COUNT(DISTINCT (_raw_patient || '|' || CODE || '|' || START))
        FROM conditions
    """).fetchone()[0]
    if c_dup > 0:
        con.execute("""
            DELETE FROM conditions WHERE rowid IN (
                SELECT rowid FROM (
                    SELECT rowid,
                           ROW_NUMBER() OVER (
                               PARTITION BY _raw_patient, CODE, START
                               ORDER BY rowid
                           ) AS rn
                    FROM conditions
                ) t WHERE rn > 1
            )
        """)
        con.execute(f"""
            INSERT INTO quarantine VALUES
            ('conditions', md5('dedup_conditions'), 'EXACT_DUPLICATE',
             'duplicate (PATIENT, CODE, START) — {c_dup} rows removed')
        """)
    _report("conditions: removed exact duplicates (PATIENT, CODE, START)", c_dup)

    # medications: exact duplicate on (PATIENT, CODE, START)
    m_dup = con.execute("""
        SELECT COUNT(*) - COUNT(DISTINCT (_raw_patient || '|' || CODE || '|' || START))
        FROM medications
    """).fetchone()[0]
    if m_dup > 0:
        con.execute("""
            DELETE FROM medications WHERE rowid IN (
                SELECT rowid FROM (
                    SELECT rowid,
                           ROW_NUMBER() OVER (
                               PARTITION BY _raw_patient, CODE, START
                               ORDER BY rowid
                           ) AS rn
                    FROM medications
                ) t WHERE rn > 1
            )
        """)
        con.execute(f"""
            INSERT INTO quarantine VALUES
            ('medications', md5('dedup_medications'), 'EXACT_DUPLICATE',
             'duplicate (PATIENT, CODE, START) — {m_dup} rows removed')
        """)
    _report("medications: removed exact duplicates (PATIENT, CODE, START)", m_dup)

    # observations: exact duplicate on (PATIENT, CODE, DATE, VALUE)
    o_dup = con.execute("""
        SELECT COUNT(*) - COUNT(DISTINCT (
            _raw_patient || '|' || CODE || '|' || DATE || '|' || VALUE
        ))
        FROM observations
    """).fetchone()[0]
    if o_dup > 0:
        con.execute("""
            DELETE FROM observations WHERE rowid IN (
                SELECT rowid FROM (
                    SELECT rowid,
                           ROW_NUMBER() OVER (
                               PARTITION BY _raw_patient, CODE, DATE, VALUE
                               ORDER BY rowid
                           ) AS rn
                    FROM observations
                ) t WHERE rn > 1
            )
        """)
        con.execute(f"""
            INSERT INTO quarantine VALUES
            ('observations', md5('dedup_observations'), 'EXACT_DUPLICATE',
             'duplicate (PATIENT, CODE, DATE, VALUE) — {o_dup} rows removed')
        """)
    _report("observations: removed exact duplicates (PATIENT, CODE, DATE, VALUE)", o_dup)

    # ── Final quarantine summary ──────────────────────────────────
    print("\n  Post-normalization quarantine totals:")
    summary = con.execute("""
        SELECT source_table, reason_code, COUNT(*) AS cnt
        FROM quarantine
        GROUP BY source_table, reason_code
        ORDER BY source_table, cnt DESC
    """).fetchall()
    for tbl, reason, cnt in summary:
        print(f"    {tbl:<16} {reason:<30} {cnt:,}")

    con.close()
    print("\n  Normalization complete.")
