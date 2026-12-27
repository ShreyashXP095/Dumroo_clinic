"""
crosscheck.py — Independent minimal SQL cross-check of the research question.
Runs directly against the processed DuckDB database.
Intentionally written as a simple, readable SQL query — separate from pipeline/query.py
so any logic error in one cannot mask an error in the other.

Usage: python scripts/crosscheck.py [--db output/clinical.duckdb]
"""

import argparse
import sys
from pathlib import Path
import duckdb


def main():
    parser = argparse.ArgumentParser(description="Independent research-question cross-check.")
    parser.add_argument("--db", default="output/clinical.duckdb", type=Path)
    args = parser.parse_args()

    if not args.db.exists():
        print(f"ERROR: DB not found: {args.db}", file=sys.stderr)
        sys.exit(1)

    con = duckdb.connect(str(args.db), read_only=True)

    # Independent SQL — deliberately flat, no CTEs shared with query.py
    sql = """
    SELECT COUNT(DISTINCT q.pseudo_patient) AS cross_check_count
    FROM (
        -- Step A: patients with metformin and their first metformin date
        SELECT
            m.pseudo_patient,
            MIN(CAST(m.START AS DATE)) AS first_met
        FROM medications m
        WHERE m.DESCRIPTION = 'metformin'
        GROUP BY m.pseudo_patient
    ) q

    -- Step B: must have type 2 diabetes (any date)
    JOIN (
        SELECT DISTINCT pseudo_patient
        FROM conditions
        WHERE CODE = '44054006'
    ) diab ON diab.pseudo_patient = q.pseudo_patient

    -- Step C: must be aged >= 18 at first metformin date (calendar age)
    JOIN patients p ON p.pseudo_id = q.pseudo_patient

    -- Step D: must have HbA1c > 5.7% strictly after first metformin date
    JOIN (
        SELECT DISTINCT pseudo_patient
        FROM observations
        WHERE CODE = '4548-4'
          AND UNITS = '%'
          AND TRY_CAST(VALUE AS DOUBLE) > 5.7
    ) hba1c ON hba1c.pseudo_patient = q.pseudo_patient

    JOIN observations obs_date ON (
        obs_date.pseudo_patient = q.pseudo_patient
        AND obs_date.CODE = '4548-4'
        AND obs_date.UNITS = '%'
        AND TRY_CAST(obs_date.VALUE AS DOUBLE) > 5.7
        AND CAST(obs_date.DATE AS DATE) > q.first_met
    )

    WHERE (
        YEAR(q.first_met) - YEAR(CAST(p.BIRTHDATE AS DATE))
        - CASE
            WHEN (MONTH(q.first_met) * 100 + DAY(q.first_met))
               < (MONTH(CAST(p.BIRTHDATE AS DATE)) * 100 + DAY(CAST(p.BIRTHDATE AS DATE)))
            THEN 1 ELSE 0
          END
    ) >= 18
    """

    count = con.execute(sql).fetchone()[0]
    con.close()
    print(f"Cross-check result: {count} patients")
    return count


if __name__ == "__main__":
    main()
