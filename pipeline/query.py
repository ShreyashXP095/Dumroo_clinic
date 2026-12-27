"""
query.py — Step 4: Aggregate-only cohort queries and research question.
Never returns individual patient records.
Applies minimum-cell-size suppression: count < 10 → suppressed; count == 0 → {"count": 0}.
"""

from typing import Any
import duckdb

_MIN_CELL = 10


def _suppress(count: int) -> dict:
    """Apply k-anonymity suppression rule."""
    if count == 0:
        return {"count": 0}
    if count < _MIN_CELL:
        return {
            "suppressed": True,
            "reason": f"count below minimum threshold of {_MIN_CELL}",
        }
    return {"count": count}


def research_question(con: duckdb.DuckDBPyConnection) -> dict:
    """
    How many distinct patients aged ≥18 when they started metformin,
    with type 2 diabetes (SNOMED 44054006), had at least one HbA1c > 5.7%
    (LOINC 4548-4, %) strictly after their first metformin date?

    Clinical rules:
    - Type 2 diabetes: any date (no ordering requirement vs metformin)
    - First metformin date: earliest START where DESCRIPTION = 'metformin'
    - Age ≥ 18: exact calendar age on first metformin date (date arithmetic, not days/365.25)
    - HbA1c: LOINC 4548-4, value > 5.7, unit %, date strictly > first metformin date
    - Result: distinct patient count
    """
    sql = """
    WITH

    -- Patients with type 2 diabetes (SNOMED 44054006) — any date
    diabetic AS (
        SELECT DISTINCT pseudo_patient
        FROM conditions
        WHERE CODE = '44054006'
    ),

    -- First metformin START date per patient
    first_metformin AS (
        SELECT
            pseudo_patient,
            MIN(CAST(START AS DATE)) AS first_met_date
        FROM medications
        WHERE DESCRIPTION = 'metformin'
        GROUP BY pseudo_patient
    ),

    -- Patients aged ≥ 18 on their first metformin date (exact calendar age)
    eligible AS (
        SELECT
            fm.pseudo_patient,
            fm.first_met_date
        FROM first_metformin fm
        JOIN patients p ON p.pseudo_id = fm.pseudo_patient
        JOIN diabetic d  ON d.pseudo_patient = fm.pseudo_patient
        WHERE
            -- Exact calendar age: year diff adjusted for whether birthday has passed
            (
                YEAR(fm.first_met_date) - YEAR(CAST(p.BIRTHDATE AS DATE))
                - CASE
                    WHEN (MONTH(fm.first_met_date) * 100 + DAY(fm.first_met_date))
                       < (MONTH(CAST(p.BIRTHDATE AS DATE)) * 100 + DAY(CAST(p.BIRTHDATE AS DATE)))
                    THEN 1 ELSE 0
                  END
            ) >= 18
    ),

    -- Qualifying HbA1c: LOINC 4548-4, value > 5.7 %, date STRICTLY after first metformin date
    qualifying_hba1c AS (
        SELECT DISTINCT o.pseudo_patient
        FROM observations o
        JOIN eligible e ON e.pseudo_patient = o.pseudo_patient
        WHERE
            o.CODE  = '4548-4'
            AND o.UNITS = '%'
            AND TRY_CAST(o.VALUE AS DOUBLE) > 5.7
            AND CAST(o.DATE AS DATE) > e.first_met_date
    )

    SELECT COUNT(DISTINCT pseudo_patient) AS patient_count
    FROM qualifying_hba1c
    """
    count = con.execute(sql).fetchone()[0]
    return _suppress(count)


def cohort_count(con: duckdb.DuckDBPyConnection, filters: dict[str, Any]) -> dict:
    """
    Generic aggregate cohort count with optional filters:
      snomed_code  — filter patients with this SNOMED diagnosis code
      drug_name    — filter patients with this generic drug name (case-insensitive)
      rxnorm_code  — filter patients with this RxNorm medication code
      loinc_code   — filter patients with this LOINC observation code
      loinc_op     — comparison operator: '>', '>=', '<', '<=', '=' (default '>')
      loinc_value  — numeric threshold for the LOINC filter
    Returns suppressed response if count < 10, {"count": 0} if zero.
    """
    wheres = []
    joins  = []

    if filters.get("snomed_code"):
        joins.append(
            "JOIN (SELECT DISTINCT pseudo_patient FROM conditions "
            f"WHERE CODE = '{_safe(filters['snomed_code'])}') cond_f "
            "ON cond_f.pseudo_patient = base.pseudo_id"
        )

    if filters.get("drug_name"):
        joins.append(
            "JOIN (SELECT DISTINCT pseudo_patient FROM medications "
            f"WHERE lower(DESCRIPTION) = lower('{_safe(filters['drug_name'])}')) med_f "
            "ON med_f.pseudo_patient = base.pseudo_id"
        )
    elif filters.get("rxnorm_code"):
        joins.append(
            "JOIN (SELECT DISTINCT pseudo_patient FROM medications "
            f"WHERE CODE = '{_safe(filters['rxnorm_code'])}') med_f "
            "ON med_f.pseudo_patient = base.pseudo_id"
        )

    if filters.get("loinc_code") and filters.get("loinc_value") is not None:
        op    = filters.get("loinc_op", ">")
        if op not in (">", ">=", "<", "<=", "="):
            op = ">"
        val   = float(filters["loinc_value"])
        joins.append(
            "JOIN (SELECT DISTINCT pseudo_patient FROM observations "
            f"WHERE CODE = '{_safe(filters['loinc_code'])}' "
            f"AND TRY_CAST(VALUE AS DOUBLE) {op} {val}) obs_f "
            "ON obs_f.pseudo_patient = base.pseudo_id"
        )

    join_sql  = "\n        ".join(joins)
    where_sql = "WHERE " + " AND ".join(wheres) if wheres else ""

    sql = f"""
        SELECT COUNT(DISTINCT base.pseudo_id) AS patient_count
        FROM patients base
        {join_sql}
        {where_sql}
    """
    count = con.execute(sql).fetchone()[0]
    return _suppress(count)


def _safe(val: str) -> str:
    """Minimal SQL injection guard: reject values containing quotes or semicolons."""
    if any(c in val for c in ("'", '"', ";", "--", "/*")):
        raise ValueError(f"Unsafe filter value rejected: {val!r}")
    return val
