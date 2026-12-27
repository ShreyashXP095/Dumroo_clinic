"""
conftest.py — Shared pytest fixtures.
All data is 100% synthetic. No real patient data, IDs, SSNs, or names appear anywhere.
Each fixture spins up a fresh in-memory DuckDB with only the rows it needs,
runs ingest + normalize + deidentify, and tears it down after the test.
"""

import csv
import io
import textwrap
from pathlib import Path

import duckdb
import pytest

from pipeline.ingest import run_ingestion
from pipeline.normalize import run_normalization
from pipeline.deidentify import run_deidentify

# Shared test salt — not a secret, only used in test fixtures
_TEST_SALT = "test-salt-fixtures"


# ── CSV builders ──────────────────────────────────────────────────────────────

def _write_csv(tmp_path: Path, filename: str, rows: list[dict]) -> Path:
    """Write a list of dicts to a CSV file and return its path."""
    p = tmp_path / filename
    if rows:
        with p.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return p


def _base_patients() -> list[dict]:
    """Minimal synthetic patient rows — no real names, SSNs, or addresses."""
    return [
        {
            "Id": "PAT-001", "BIRTHDATE": "1970-01-15", "DEATHDATE": "",
            "SSN": "000-00-0001", "DRIVERS": "", "PASSPORT": "",
            "PREFIX": "", "FIRST": "Synthetic", "LAST": "Alpha",
            "SUFFIX": "", "MAIDEN": "", "MARITAL": "M",
            "RACE": "white", "ETHNICITY": "nonhispanic", "GENDER": "M",
            "BIRTHPLACE": "Testville", "ADDRESS": "1 Test St",
            "CITY": "Testcity", "STATE": "TS", "COUNTY": "Testcounty",
            "ZIP": "00001", "LAT": "0.0", "LON": "0.0",
            "HEALTHCARE_EXPENSES": "1000.0", "HEALTHCARE_COVERAGE": "500.0",
        },
        {
            "Id": "PAT-002", "BIRTHDATE": "1990-06-20", "DEATHDATE": "",
            "SSN": "000-00-0002", "DRIVERS": "", "PASSPORT": "",
            "PREFIX": "", "FIRST": "Synthetic", "LAST": "Beta",
            "SUFFIX": "", "MAIDEN": "", "MARITAL": "",
            "RACE": "black", "ETHNICITY": "nonhispanic", "GENDER": "F",
            "BIRTHPLACE": "Testville", "ADDRESS": "2 Test St",
            "CITY": "Testcity", "STATE": "TS", "COUNTY": "Testcounty",
            "ZIP": "00002", "LAT": "0.0", "LON": "0.0",
            "HEALTHCARE_EXPENSES": "2000.0", "HEALTHCARE_COVERAGE": "1000.0",
        },
    ]


def _base_conditions(patients=("PAT-001", "PAT-002")) -> list[dict]:
    return [
        {
            "START": "2010-03-01", "STOP": "",
            "PATIENT": p, "ENCOUNTER": "ENC-001",
            "CODE": "44054006", "DESCRIPTION": "Diabetes",
        }
        for p in patients
    ]


def _base_medications(patients=("PAT-001", "PAT-002")) -> list[dict]:
    return [
        {
            "START": "2015-05-01T08:00:00Z", "STOP": "",
            "PATIENT": p, "PAYER": "PAY-001", "ENCOUNTER": "ENC-001",
            "CODE": "860975", "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
            "BASE_COST": "10.0", "PAYER_COVERAGE": "5.0", "DISPENSES": "30",
            "TOTALCOST": "10.0", "REASONCODE": "44054006", "REASONDESCRIPTION": "Diabetes",
        }
        for p in patients
    ]


def _base_hba1c_obs(patient: str, value: str, units: str = "%",
                    date: str = "2015-07-01T09:00:00Z") -> dict:
    """A single HbA1c observation row."""
    return {
        "DATE": date, "PATIENT": patient, "ENCOUNTER": "ENC-001",
        "CODE": "4548-4", "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood",
        "VALUE": value, "UNITS": units, "TYPE": "numeric",
    }


def _make_db(tmp_path: Path, patients, conditions, medications, observations) -> duckdb.DuckDBPyConnection:
    """
    Write synthetic CSVs to tmp_path, run the full pipeline (ingest→normalize→deidentify),
    and return an open read-write connection to the in-memory-ish DuckDB.
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "test.duckdb"

    _write_csv(data_dir, "patients.csv",     patients)
    _write_csv(data_dir, "conditions.csv",   conditions)
    _write_csv(data_dir, "medications.csv",  medications)
    _write_csv(data_dir, "observations.csv", observations)

    run_ingestion(data_dir, db_path)
    run_normalization(db_path)
    run_deidentify(db_path, _TEST_SALT)

    return duckdb.connect(str(db_path))


# ── Shared fixtures ───────────────────────────────────────────────────────────

@pytest.fixture()
def clean_db(tmp_path):
    """
    A fully processed DB with two synthetic patients who both qualify for the
    research question (type 2 diabetes + metformin age ≥18 + HbA1c > 5.7% after metformin).
    Used as a baseline for suppression and query tests.
    """
    obs = [
        _base_hba1c_obs("PAT-001", "7.5"),   # > 5.7, after metformin → qualifies
        _base_hba1c_obs("PAT-002", "6.1"),   # > 5.7, after metformin → qualifies
    ]
    con = _make_db(
        tmp_path,
        _base_patients(),
        _base_conditions(),
        _base_medications(),
        obs,
    )
    yield con
    con.close()
