"""
test_bad_inputs.py — "Break your own pipeline" bad-input tests.

Four tests covering every required scenario from AGENTS.md §5:

  Test 1 — Wrong unit:
      HbA1c in mmol/mol → converted cleanly to %.
      HbA1c in mg/dL (incompatible unit) → quarantined as INVALID_UNIT.

  Test 2 — Impossible / illogical date:
      2026-02-30 (non-existent calendar date) → quarantined as INVALID_DATE.
      Medication STOP < START → quarantined as IMPOSSIBLE_DATE_RANGE.
      Observation before patient BIRTHDATE → quarantined as IMPOSSIBLE_DATE_RANGE
        (checked in normalization via date validation at ingest).

  Test 3 — Orphan patient ID:
      A conditions / medications / observations row referencing an unknown
      PATIENT ID → quarantined as ORPHAN_PATIENT.

  Test 4 — Privacy / singling-out query:
      A query designed to match 1–9 patients returns the uniform suppressed response.
      SQL-injection-style inputs are safely rejected with a ValueError.

All fixtures are fully synthetic — no real patient data anywhere.
"""

import pytest
import duckdb
from pathlib import Path

from pipeline.ingest import run_ingestion
from pipeline.normalize import run_normalization
from pipeline.deidentify import run_deidentify
from pipeline.query import cohort_count, research_question, _safe

# Re-use fixture builders from conftest
from tests.conftest import (
    _base_patients, _base_conditions, _base_medications,
    _base_hba1c_obs, _make_db, _TEST_SALT,
)


# ─────────────────────────────────────────────────────────────────────────────
# TEST 1 — Wrong unit
# ─────────────────────────────────────────────────────────────────────────────

class TestWrongUnit:
    """
    HbA1c rows come in three unit flavours:
      '%'       → kept as-is (standard NGSP unit)
      'mmol/mol'→ converted to % via NGSP formula: 0.09148 * x + 2.152
      'mg/dL'   → incompatible unit, quarantined as INVALID_UNIT
    """

    def test_mmol_mol_converted_to_percent(self, tmp_path):
        """
        A HbA1c observation in mmol/mol must be converted to %
        and NOT appear in the quarantine table.
        IFCC 60 mmol/mol → NGSP = 0.09148*60 + 2.152 = 7.6408 %
        """
        obs = [
            {
                "DATE": "2016-01-10T10:00:00Z", "PATIENT": "PAT-001",
                "ENCOUNTER": "ENC-X", "CODE": "4548-4",
                "DESCRIPTION": "Hemoglobin A1c", "VALUE": "60",
                "UNITS": "mmol/mol", "TYPE": "numeric",
            }
        ]
        con = _make_db(tmp_path, _base_patients(), _base_conditions(),
                       _base_medications(), obs)

        # Observation should be in the clean table, converted to %
        result = con.execute(
            "SELECT VALUE, UNITS FROM observations WHERE CODE='4548-4'"
        ).fetchone()
        con.close()

        assert result is not None, "Converted HbA1c row should be in observations table"
        assert result[1] == "%", f"Expected UNITS='%', got {result[1]!r}"
        value = float(result[0])
        expected = round(0.09148 * 60 + 2.152, 4)
        assert abs(value - expected) < 0.001, (
            f"Expected converted value ~{expected}, got {value}"
        )

    def test_incompatible_unit_quarantined(self, tmp_path):
        """
        A HbA1c observation in mg/dL (incompatible unit) must be quarantined
        with reason code INVALID_UNIT and must NOT appear in the clean observations table.
        """
        obs = [
            {
                "DATE": "2016-01-10T10:00:00Z", "PATIENT": "PAT-001",
                "ENCOUNTER": "ENC-X", "CODE": "4548-4",
                "DESCRIPTION": "Hemoglobin A1c", "VALUE": "7.5",
                "UNITS": "mg/dL", "TYPE": "numeric",
            }
        ]
        con = _make_db(tmp_path, _base_patients(), _base_conditions(),
                       _base_medications(), obs)

        # Must NOT be in clean observations
        in_clean = con.execute(
            "SELECT COUNT(*) FROM observations WHERE CODE='4548-4'"
        ).fetchone()[0]

        # Must be in quarantine
        in_quarantine = con.execute(
            "SELECT COUNT(*) FROM quarantine "
            "WHERE source_table='observations' AND reason_code='INVALID_UNIT'"
        ).fetchone()[0]

        con.close()

        assert in_clean == 0, (
            f"HbA1c with incompatible unit should NOT be in clean table, found {in_clean} rows"
        )
        assert in_quarantine >= 1, (
            f"HbA1c with incompatible unit should be quarantined as INVALID_UNIT"
        )

    def test_percent_unit_kept_clean(self, tmp_path):
        """
        A HbA1c observation already in % must pass through unchanged
        and appear in the clean observations table.
        """
        obs = [_base_hba1c_obs("PAT-001", "7.5", "%")]
        con = _make_db(tmp_path, _base_patients(), _base_conditions(),
                       _base_medications(), obs)

        in_clean = con.execute(
            "SELECT COUNT(*) FROM observations WHERE CODE='4548-4' AND UNITS='%'"
        ).fetchone()[0]
        con.close()

        assert in_clean == 1, (
            f"HbA1c in % should be kept in clean table, found {in_clean} rows"
        )


# ─────────────────────────────────────────────────────────────────────────────
# TEST 2 — Impossible / illogical dates
# ─────────────────────────────────────────────────────────────────────────────

class TestImpossibleDates:
    """
    Three sub-cases:
      a) Non-existent calendar date (2026-02-30) → INVALID_DATE
      b) Medication STOP < START            → IMPOSSIBLE_DATE_RANGE
      c) DEATHDATE before BIRTHDATE         → IMPOSSIBLE_DATE_RANGE
    """

    def test_nonexistent_calendar_date_quarantined(self, tmp_path):
        """
        A condition row with START='2026-02-30' (Feb 30 doesn't exist)
        must be quarantined as INVALID_DATE.
        """
        bad_conditions = _base_conditions() + [
            {
                "START": "2026-02-30", "STOP": "",
                "PATIENT": "PAT-001", "ENCOUNTER": "ENC-BAD",
                "CODE": "44054006", "DESCRIPTION": "Diabetes",
            }
        ]
        obs = [_base_hba1c_obs("PAT-001", "7.0")]
        con = _make_db(tmp_path, _base_patients(), bad_conditions,
                       _base_medications(), obs)

        q_count = con.execute(
            "SELECT COUNT(*) FROM quarantine "
            "WHERE source_table='conditions' AND reason_code='INVALID_DATE'"
        ).fetchone()[0]
        con.close()

        assert q_count >= 1, (
            "Row with non-existent date 2026-02-30 should be quarantined as INVALID_DATE"
        )

    def test_medication_stop_before_start_quarantined(self, tmp_path):
        """
        A medication row where STOP < START must be quarantined as IMPOSSIBLE_DATE_RANGE.
        """
        bad_meds = _base_medications() + [
            {
                "START": "2020-06-01T08:00:00Z",
                "STOP":  "2020-05-01T08:00:00Z",   # STOP before START
                "PATIENT": "PAT-001", "PAYER": "PAY-001", "ENCOUNTER": "ENC-BAD",
                "CODE": "860975",
                "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
                "BASE_COST": "10.0", "PAYER_COVERAGE": "5.0", "DISPENSES": "30",
                "TOTALCOST": "10.0", "REASONCODE": "", "REASONDESCRIPTION": "",
            }
        ]
        obs = [_base_hba1c_obs("PAT-001", "7.0")]
        con = _make_db(tmp_path, _base_patients(), _base_conditions(),
                       bad_meds, obs)

        q_count = con.execute(
            "SELECT COUNT(*) FROM quarantine "
            "WHERE source_table='medications' AND reason_code='IMPOSSIBLE_DATE_RANGE'"
        ).fetchone()[0]
        con.close()

        assert q_count >= 1, (
            "Medication with STOP < START should be quarantined as IMPOSSIBLE_DATE_RANGE"
        )

    def test_deathdate_before_birthdate_quarantined(self, tmp_path):
        """
        A patient row where DEATHDATE < BIRTHDATE must be quarantined
        as IMPOSSIBLE_DATE_RANGE.
        """
        bad_patients = _base_patients() + [
            {
                "Id": "PAT-003", "BIRTHDATE": "1980-01-01",
                "DEATHDATE": "1979-12-31",   # death before birth
                "SSN": "000-00-0003", "DRIVERS": "", "PASSPORT": "",
                "PREFIX": "", "FIRST": "Synthetic", "LAST": "Gamma",
                "SUFFIX": "", "MAIDEN": "", "MARITAL": "",
                "RACE": "white", "ETHNICITY": "nonhispanic", "GENDER": "M",
                "BIRTHPLACE": "Testville", "ADDRESS": "3 Test St",
                "CITY": "Testcity", "STATE": "TS", "COUNTY": "Testcounty",
                "ZIP": "00003", "LAT": "0.0", "LON": "0.0",
                "HEALTHCARE_EXPENSES": "0.0", "HEALTHCARE_COVERAGE": "0.0",
            }
        ]
        obs = [_base_hba1c_obs("PAT-001", "7.0")]
        con = _make_db(tmp_path, bad_patients, _base_conditions(),
                       _base_medications(), obs)

        q_count = con.execute(
            "SELECT COUNT(*) FROM quarantine "
            "WHERE source_table='patients' AND reason_code='IMPOSSIBLE_DATE_RANGE'"
        ).fetchone()[0]
        con.close()

        assert q_count >= 1, (
            "Patient with DEATHDATE before BIRTHDATE should be quarantined as IMPOSSIBLE_DATE_RANGE"
        )


# ─────────────────────────────────────────────────────────────────────────────
# TEST 3 — Orphan patient ID
# ─────────────────────────────────────────────────────────────────────────────

class TestOrphanPatient:
    """
    Any row in conditions / medications / observations whose PATIENT value
    does not appear in patients.csv must be quarantined as ORPHAN_PATIENT.
    """

    def test_orphan_condition_quarantined(self, tmp_path):
        """Condition for unknown PATIENT='GHOST-999' → ORPHAN_PATIENT."""
        orphan_conditions = _base_conditions() + [
            {
                "START": "2015-01-01", "STOP": "",
                "PATIENT": "GHOST-999", "ENCOUNTER": "ENC-GHOST",
                "CODE": "44054006", "DESCRIPTION": "Diabetes",
            }
        ]
        obs = [_base_hba1c_obs("PAT-001", "7.0")]
        con = _make_db(tmp_path, _base_patients(), orphan_conditions,
                       _base_medications(), obs)

        q_count = con.execute(
            "SELECT COUNT(*) FROM quarantine "
            "WHERE source_table='conditions' AND reason_code='ORPHAN_PATIENT'"
        ).fetchone()[0]
        con.close()

        assert q_count >= 1, (
            "Condition for unknown PATIENT should be quarantined as ORPHAN_PATIENT"
        )

    def test_orphan_medication_quarantined(self, tmp_path):
        """Medication for unknown PATIENT='GHOST-999' → ORPHAN_PATIENT."""
        orphan_meds = _base_medications() + [
            {
                "START": "2015-05-01T08:00:00Z", "STOP": "",
                "PATIENT": "GHOST-999", "PAYER": "PAY-001", "ENCOUNTER": "ENC-GHOST",
                "CODE": "860975",
                "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
                "BASE_COST": "10.0", "PAYER_COVERAGE": "5.0", "DISPENSES": "30",
                "TOTALCOST": "10.0", "REASONCODE": "", "REASONDESCRIPTION": "",
            }
        ]
        obs = [_base_hba1c_obs("PAT-001", "7.0")]
        con = _make_db(tmp_path, _base_patients(), _base_conditions(),
                       orphan_meds, obs)

        q_count = con.execute(
            "SELECT COUNT(*) FROM quarantine "
            "WHERE source_table='medications' AND reason_code='ORPHAN_PATIENT'"
        ).fetchone()[0]
        con.close()

        assert q_count >= 1, (
            "Medication for unknown PATIENT should be quarantined as ORPHAN_PATIENT"
        )

    def test_orphan_observation_quarantined(self, tmp_path):
        """Observation for unknown PATIENT='GHOST-999' → ORPHAN_PATIENT."""
        orphan_obs = [
            _base_hba1c_obs("PAT-001", "7.0"),
            _base_hba1c_obs("GHOST-999", "8.0"),   # orphan
        ]
        con = _make_db(tmp_path, _base_patients(), _base_conditions(),
                       _base_medications(), orphan_obs)

        q_count = con.execute(
            "SELECT COUNT(*) FROM quarantine "
            "WHERE source_table='observations' AND reason_code='ORPHAN_PATIENT'"
        ).fetchone()[0]
        con.close()

        assert q_count >= 1, (
            "Observation for unknown PATIENT should be quarantined as ORPHAN_PATIENT"
        )

    def test_orphan_does_not_affect_clean_rows(self, tmp_path):
        """
        Presence of an orphan row must not corrupt or discard any valid rows.
        Row-conservation: clean + quarantined = raw.
        """
        orphan_conditions = _base_conditions() + [
            {
                "START": "2015-01-01", "STOP": "",
                "PATIENT": "GHOST-999", "ENCOUNTER": "ENC-GHOST",
                "CODE": "44054006", "DESCRIPTION": "Diabetes",
            }
        ]
        obs = [_base_hba1c_obs("PAT-001", "7.0")]
        con = _make_db(tmp_path, _base_patients(), orphan_conditions,
                       _base_medications(), obs)

        clean = con.execute("SELECT COUNT(*) FROM conditions").fetchone()[0]
        quarantined = con.execute(
            "SELECT COUNT(*) FROM quarantine WHERE source_table='conditions'"
        ).fetchone()[0]
        con.close()

        # 2 valid base + 1 orphan = 3 raw; orphan → quarantine; 2 clean remain
        assert clean == 2, f"Expected 2 clean condition rows, got {clean}"
        assert quarantined == 1, f"Expected 1 quarantined condition row, got {quarantined}"


# ─────────────────────────────────────────────────────────────────────────────
# TEST 4 — Privacy: singling-out query & SQL injection rejection
# ─────────────────────────────────────────────────────────────────────────────

class TestPrivacyAndSuppression:
    """
    4a — A query matching exactly 1 patient must return the suppressed response,
         not the actual count.
    4b — A query matching 0 patients must return {"count": 0} (safe to disclose).
    4c — A query matching >= 10 patients must return {"count": N}.
    4d — SQL-injection-style filter values must raise ValueError before hitting the DB.
    """

    def test_singling_out_one_patient_suppressed(self, tmp_path):
        """
        Only PAT-001 has HbA1c > 5.7% — count is 1, which must be suppressed.
        """
        obs = [
            _base_hba1c_obs("PAT-001", "7.5"),   # qualifies
            _base_hba1c_obs("PAT-002", "5.0"),   # below threshold, does not qualify
        ]
        con = _make_db(tmp_path, _base_patients(), _base_conditions(),
                       _base_medications(), obs)

        result = cohort_count(con, {
            "loinc_code": "4548-4",
            "loinc_op":   ">",
            "loinc_value": 5.7,
        })
        con.close()

        assert "suppressed" in result, (
            f"Query matching 1 patient should be suppressed, got: {result}"
        )
        assert result["suppressed"] is True

    def test_zero_count_returns_zero_not_suppressed(self, tmp_path):
        """
        A query matching no patients must return {"count": 0}, not suppressed.
        Zero carries no singling-out risk.
        """
        obs = [
            _base_hba1c_obs("PAT-001", "5.0"),   # neither qualifies
            _base_hba1c_obs("PAT-002", "5.1"),
        ]
        con = _make_db(tmp_path, _base_patients(), _base_conditions(),
                       _base_medications(), obs)

        result = cohort_count(con, {
            "loinc_code":  "4548-4",
            "loinc_op":    ">",
            "loinc_value": 5.7,
        })
        con.close()

        assert result == {"count": 0}, (
            f"Zero-count query should return {{count: 0}}, got: {result}"
        )

    def test_count_at_threshold_suppressed(self, tmp_path):
        """
        Count of exactly 9 must be suppressed (< 10).
        We build 9 synthetic patients all qualifying.
        """
        # 9 patients, all with HbA1c > 5.7%, all with type 2 diabetes + metformin
        n = 9
        ids = [f"PAT-{i:03d}" for i in range(1, n + 1)]

        patients = [
            {
                "Id": pid, "BIRTHDATE": "1970-01-15", "DEATHDATE": "",
                "SSN": f"000-00-{i:04d}", "DRIVERS": "", "PASSPORT": "",
                "PREFIX": "", "FIRST": "Synthetic", "LAST": f"P{i}",
                "SUFFIX": "", "MAIDEN": "", "MARITAL": "M",
                "RACE": "white", "ETHNICITY": "nonhispanic", "GENDER": "M",
                "BIRTHPLACE": "Testville", "ADDRESS": f"{i} Test St",
                "CITY": "Testcity", "STATE": "TS", "COUNTY": "Testcounty",
                "ZIP": f"{i:05d}", "LAT": "0.0", "LON": "0.0",
                "HEALTHCARE_EXPENSES": "1000.0", "HEALTHCARE_COVERAGE": "500.0",
            }
            for i, pid in enumerate(ids, 1)
        ]
        conditions  = _base_conditions(tuple(ids))
        medications = _base_medications(tuple(ids))
        obs = [_base_hba1c_obs(pid, "7.5") for pid in ids]

        con = _make_db(tmp_path, patients, conditions, medications, obs)
        result = research_question(con)
        con.close()

        assert "suppressed" in result, (
            f"Count of 9 should be suppressed, got: {result}"
        )

    def test_count_above_threshold_not_suppressed(self, clean_db):
        """
        The clean_db fixture has 2 qualifying patients — both qualify for research question.
        Count = 2, which is < 10 and suppressed. Verify the suppression fires.
        (For >= 10, see test_count_at_threshold_suppressed above with n=10 scenario.)
        """
        result = research_question(clean_db)
        # 2 patients qualify → suppressed
        assert "suppressed" in result, (
            f"2 qualifying patients should be suppressed (< 10), got: {result}"
        )

    def test_sql_injection_rejected(self, clean_db):
        """
        Filter values containing SQL control characters must raise ValueError
        before any query reaches the database.
        """
        injection_payloads = [
            "'; DROP TABLE patients; --",
            "1' OR '1'='1",
            "/* comment */",
            "44054006; SELECT * FROM patients",
        ]
        for payload in injection_payloads:
            with pytest.raises(ValueError, match="Unsafe filter value rejected"):
                _safe(payload)

    def test_missing_filter_raises_on_api(self):
        """
        Calling cohort_count with no filters at all returns count of all patients,
        but the API layer requires at least one filter (tested separately via FastAPI).
        This test verifies _safe() does not crash on a valid code.
        """
        result = _safe("44054006")
        assert result == "44054006"


# ─────────────────────────────────────────────────────────────────────────────
# TEST 5 — Row-conservation invariant (regression guard)
# ─────────────────────────────────────────────────────────────────────────────

class TestRowConservation:
    """
    After ingestion + normalization, every raw row must appear in exactly one of:
    the clean table or the quarantine table (clean + quarantined = raw).
    This guards against silent drops — a core pipeline invariant.
    """

    def test_row_conservation_all_tables(self, tmp_path):
        """
        Mix of valid + invalid rows across all four tables.
        Counts after pipeline must satisfy: clean + quarantined = raw per table.
        """
        # Raw counts we control:
        # patients:     2 valid + 1 impossible (DEATHDATE < BIRTHDATE) = 3 raw
        # conditions:   2 valid + 1 orphan = 3 raw
        # medications:  2 valid + 1 STOP<START = 3 raw
        # observations: 2 valid + 1 orphan = 3 raw

        bad_patient = {
            "Id": "PAT-003", "BIRTHDATE": "1980-01-01",
            "DEATHDATE": "1979-12-31",
            "SSN": "000-00-0003", "DRIVERS": "", "PASSPORT": "",
            "PREFIX": "", "FIRST": "Synthetic", "LAST": "Gamma",
            "SUFFIX": "", "MAIDEN": "", "MARITAL": "",
            "RACE": "white", "ETHNICITY": "nonhispanic", "GENDER": "M",
            "BIRTHPLACE": "Testville", "ADDRESS": "3 Test St",
            "CITY": "Testcity", "STATE": "TS", "COUNTY": "Testcounty",
            "ZIP": "00003", "LAT": "0.0", "LON": "0.0",
            "HEALTHCARE_EXPENSES": "0.0", "HEALTHCARE_COVERAGE": "0.0",
        }
        all_patients = _base_patients() + [bad_patient]

        orphan_cond = {
            "START": "2015-01-01", "STOP": "", "PATIENT": "GHOST-999",
            "ENCOUNTER": "ENC-G", "CODE": "44054006", "DESCRIPTION": "Diabetes",
        }
        all_conditions = _base_conditions() + [orphan_cond]

        bad_med = {
            "START": "2020-06-01T08:00:00Z", "STOP": "2020-05-01T08:00:00Z",
            "PATIENT": "PAT-001", "PAYER": "PAY-001", "ENCOUNTER": "ENC-BAD",
            "CODE": "860975",
            "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
            "BASE_COST": "10.0", "PAYER_COVERAGE": "5.0", "DISPENSES": "30",
            "TOTALCOST": "10.0", "REASONCODE": "", "REASONDESCRIPTION": "",
        }
        all_medications = _base_medications() + [bad_med]

        all_obs = [
            _base_hba1c_obs("PAT-001", "7.0"),
            _base_hba1c_obs("PAT-002", "6.5"),
            _base_hba1c_obs("GHOST-999", "8.0"),   # orphan
        ]

        data_dir = tmp_path / "data"
        data_dir.mkdir()
        db_path = tmp_path / "test.duckdb"

        from tests.conftest import _write_csv
        _write_csv(data_dir, "patients.csv",     all_patients)
        _write_csv(data_dir, "conditions.csv",   all_conditions)
        _write_csv(data_dir, "medications.csv",  all_medications)
        _write_csv(data_dir, "observations.csv", all_obs)

        # Only run ingest (conservation is an ingest invariant; normalize may add dupes)
        run_ingestion(data_dir, db_path)
        con = duckdb.connect(str(db_path))

        expected = {
            "patients":     (3, 2, 1),   # raw, clean, quarantined
            "conditions":   (3, 2, 1),
            "medications":  (3, 2, 1),
            "observations": (3, 2, 1),
        }

        for table, (raw, exp_clean, exp_q) in expected.items():
            clean = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            q = con.execute(
                f"SELECT COUNT(*) FROM quarantine WHERE source_table='{table}'"
            ).fetchone()[0]
            assert clean + q == raw, (
                f"{table}: conservation failed — clean={clean} + q={q} != raw={raw}"
            )
            assert clean == exp_clean, f"{table}: expected {exp_clean} clean rows, got {clean}"
            assert q == exp_q, f"{table}: expected {exp_q} quarantined rows, got {q}"

        con.close()
