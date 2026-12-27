"""
test_date_shift.py — Bonus: per-patient date shifting tests.

Asserts that:
  1. The research question answer is IDENTICAL with date shifting enabled vs disabled.
  2. Date offsets are deterministic — same pseudo_id always produces same delta.
  3. All date columns shift by the same delta per patient (relative order preserved).
  4. Blank STOP / DEATHDATE (legitimate nulls) remain NULL after shifting.
  5. Row counts are unchanged after shifting.

All fixtures are fully synthetic. No real patient data.
"""

import pytest
import duckdb
from pathlib import Path

from pipeline.ingest import run_ingestion
from pipeline.normalize import run_normalization
from pipeline.deidentify import run_deidentify
from pipeline.date_shift import run_date_shift, _compute_offset
from pipeline.query import research_question

from tests.conftest import (
    _base_patients, _base_conditions, _base_medications,
    _base_hba1c_obs, _make_db, _write_csv, _TEST_SALT,
)


# ── Helper: build a DB with date shifting applied ────────────────────────────

def _make_shifted_db(tmp_path: Path) -> duckdb.DuckDBPyConnection:
    """Build the standard 2-patient fixture, run full pipeline + date shift."""
    obs = [
        _base_hba1c_obs("PAT-001", "7.5"),
        _base_hba1c_obs("PAT-002", "6.1"),
    ]
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "shifted.duckdb"

    _write_csv(data_dir, "patients.csv",     _base_patients())
    _write_csv(data_dir, "conditions.csv",   _base_conditions())
    _write_csv(data_dir, "medications.csv",  _base_medications())
    _write_csv(data_dir, "observations.csv", obs)

    run_ingestion(data_dir, db_path)
    run_normalization(db_path)
    run_deidentify(db_path, _TEST_SALT)
    run_date_shift(db_path)
    return duckdb.connect(str(db_path))


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestDateShift:

    def test_research_answer_unchanged_after_shift(self, tmp_path):
        """
        Core invariant: shifting all dates by the same per-patient delta
        preserves relative ordering between events, so the research question
        answer must be identical with shifting on vs. off.
        """
        obs = [
            _base_hba1c_obs("PAT-001", "7.5"),
            _base_hba1c_obs("PAT-002", "6.1"),
        ]
        # Without shift
        con_no_shift = _make_db(tmp_path / "no_shift", _base_patients(),
                                _base_conditions(), _base_medications(), obs)
        answer_no_shift = research_question(con_no_shift)
        con_no_shift.close()

        # With shift
        con_shifted = _make_shifted_db(tmp_path / "with_shift")
        answer_shifted = research_question(con_shifted)
        con_shifted.close()

        assert answer_no_shift == answer_shifted, (
            f"Research answer changed after date shift: "
            f"without={answer_no_shift}, with={answer_shifted}"
        )

    def test_offset_is_deterministic(self):
        """
        The same pseudo_id must always produce the same delta.
        Called twice — must return identical results.
        """
        pid = "abcd1234ef567890"
        d1 = _compute_offset(pid)
        d2 = _compute_offset(pid)
        assert d1 == d2, f"Offset not deterministic: {d1} != {d2}"

    def test_offset_in_valid_range(self):
        """Delta must be in [-365, +365] for any pseudo_id."""
        test_ids = [
            "0000000000000000",
            "ffffffffffffffff",
            "abcd1234ef567890",
            "1111111111111111",
            "deadbeefcafebabe",
        ]
        for pid in test_ids:
            delta = _compute_offset(pid)
            assert -365 <= delta <= 365, (
                f"Offset {delta} out of range [-365, +365] for pseudo_id {pid}"
            )

    def test_different_patients_can_have_different_offsets(self):
        """
        Two different pseudo_ids should (almost certainly) have different offsets.
        This is a probabilistic sanity check — not a strict requirement.
        """
        ids = [f"{i:016x}" for i in range(50)]
        offsets = [_compute_offset(pid) for pid in ids]
        unique = len(set(offsets))
        assert unique > 10, (
            f"Expected diverse offsets for 50 patients, got only {unique} distinct values"
        )

    def test_row_counts_unchanged_after_shift(self, tmp_path):
        """Shifting dates must not add or remove any rows."""
        obs = [
            _base_hba1c_obs("PAT-001", "7.5"),
            _base_hba1c_obs("PAT-002", "6.1"),
        ]
        # Counts before shift
        con_before = _make_db(tmp_path / "before", _base_patients(),
                              _base_conditions(), _base_medications(), obs)
        counts_before = {
            tbl: con_before.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            for tbl in ("patients", "conditions", "medications", "observations")
        }
        con_before.close()

        # Counts after shift
        con_after = _make_shifted_db(tmp_path / "after")
        counts_after = {
            tbl: con_after.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            for tbl in ("patients", "conditions", "medications", "observations")
        }
        con_after.close()

        for tbl in counts_before:
            assert counts_before[tbl] == counts_after[tbl], (
                f"{tbl}: row count changed after shift — "
                f"before={counts_before[tbl]}, after={counts_after[tbl]}"
            )

    def test_null_dates_remain_null_after_shift(self, tmp_path):
        """
        Blank STOP (ongoing diagnosis/medication) and blank DEATHDATE (alive patient)
        must remain NULL after shifting — they are legitimate, not errors.
        """
        con = _make_shifted_db(tmp_path)

        # patients — DEATHDATE should still be NULL (our synthetic patients are alive)
        null_death = con.execute(
            "SELECT COUNT(*) FROM patients WHERE DEATHDATE IS NULL"
        ).fetchone()[0]

        # conditions — STOP should still be NULL (ongoing diagnosis)
        null_stop_cond = con.execute(
            "SELECT COUNT(*) FROM conditions WHERE STOP IS NULL"
        ).fetchone()[0]

        con.close()

        assert null_death == 2, (
            f"Expected 2 patients with NULL DEATHDATE after shift, got {null_death}"
        )
        assert null_stop_cond == 2, (
            f"Expected 2 conditions with NULL STOP after shift, got {null_stop_cond}"
        )

    def test_relative_date_order_preserved_within_patient(self, tmp_path):
        """
        For each patient, their metformin START must still be before their
        HbA1c DATE after shifting (the qualifying temporal relationship is preserved).
        """
        con = _make_shifted_db(tmp_path)

        # Every qualifying HbA1c observation must still be after the patient's first metformin date
        violations = con.execute("""
            SELECT COUNT(*)
            FROM observations o
            JOIN (
                SELECT pseudo_patient, MIN(CAST(START AS DATE)) AS first_met
                FROM medications
                WHERE DESCRIPTION = 'metformin'
                GROUP BY pseudo_patient
            ) m ON m.pseudo_patient = o.pseudo_patient
            WHERE o.CODE = '4548-4'
              AND CAST(o.DATE AS DATE) <= m.first_met
        """).fetchone()[0]
        con.close()

        # Our fixture has HbA1c on 2015-07-01, metformin start 2015-05-01
        # After shift both move by same delta → HbA1c still after metformin
        assert violations == 0, (
            f"Date shift broke temporal ordering: {violations} HbA1c rows "
            f"are no longer strictly after first metformin date"
        )
