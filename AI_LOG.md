# AI_LOG.md — Honest Hackathon AI Log (Dumroo 2026)
> Required submission artifact. Log what AI was used for, every mistake or wrong assumption it made, and what was changed or rejected. Never fabricate entries — log real events as they happen.

---

## What AI Was Used For
- Generating the full pipeline codebase from the AGENTS.md spec and PDF problem statement
- Writing the read-only profiling script
- Designing the phased build plan
- Drafting CONTEXT.md, README.md, DESIGN.md
- Writing all tests (bad-input, date shift, row-conservation)
- Writing the PII leakage scanner and date shifting bonus features

---

## Mistakes, Wrong Assumptions & Fixes

| # | Phase | What AI Got Wrong / Assumed | What Was Changed |
|---|---|---|---|
| 1 | Phase 0 | Assumed data was at `D:\Dumroo_Clinic\data\coherent-clinical-data-csv` based on agreed convention. Actual path was `D:\Dumroo_Clinic\csv_data\coherent-clinical-data-csv`. | Corrected path after user confirmation. |
| 2 | Phase 5 | Wrote de-identification using Python `fetchall()` to iterate all rows and do pseudonym replacement in Python — timed out at 120s on 1.4M observation rows. | Rewrote to build pseudonym map in Python (3,539 IDs only), bulk-insert into a DuckDB TEMP TABLE, then do all replacements via SQL `JOIN`. |
| 3 | Phase 7 | `ingest.py` date validation used `TRY_CAST(strptime(...))` which throws a hard `ConversionException` on out-of-range dates like `2026-02-30` instead of returning NULL. Impossible dates crashed the pipeline rather than being quarantined. | Switched to `TRY_STRPTIME(...)` which returns NULL safely — quarantine WHERE clause then captures them correctly. |
| 4 | Phase 7 | `normalize.py` quarantine INSERT for HbA1c INVALID_UNIT rows referenced column `PATIENT` — but after ingest the column is `_raw_patient` (de-identification had not yet run). Caused a `BinderException`. | Fixed to `_raw_patient` in both invalid-unit and blank-unit quarantine INSERTs. |
| 5 | Phase 8 | PII scanner applied raw UUID regex to ALL VARCHAR columns — flagged `PAYER` in medications (payer/insurance IDs are UUIDs, not patient IDs). False positive caused scanner to fail on clean data. | Scoped UUID check to patient-key columns only (`pseudo_id`, `pseudo_patient`). SSN check still runs on all columns. |
| 6 | Phase 8 | `_make_db` in conftest and `_make_shifted_db` in test_date_shift both called `data_dir.mkdir()` without `parents=True`. Sub-paths like `tmp_path / "no_shift" / "data"` failed on Windows because the intermediate directory didn't exist. | Changed all `mkdir()` calls to `mkdir(parents=True, exist_ok=True)`. |

---

## Rejected Designs
- **Python-side row iteration for pseudonymization** (Phase 5): rejected because it timed out on 1.4M rows. Replaced with SQL JOIN approach.
- **UUID scan on all VARCHAR columns** (Phase 8): rejected as producing false positives on legitimate business UUIDs (PAYER IDs). Scoped to patient-key columns only.

---

## Notes
- All clinical logic, deduplication keys, suppression rules, and privacy decisions were reviewed and approved by the developer before implementation.
- Research question answer of **66 patients** independently verified by both `pipeline/query.py` and `scripts/crosscheck.py` (separate SQL, same result).
