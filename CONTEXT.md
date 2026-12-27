# CONTEXT.md — Mini Clinical Data Platform (Dumroo Hackathon 2026)
> Single source of truth. Zero PII. Re-read at the start of every session and before touching schema, clinical logic, privacy, or API contracts.

---

## Project Snapshot
- **Phase:** 4 — Normalization
- **Deadline:** 28 Dec 2026, 7:00 PM IST (~24 hrs from start)
- **OS/Shell:** Windows / Git Bash
- **Stack:** Python 3.11+ · DuckDB · FastAPI · pytest · uv
- **Data default:** `D:\Dumroo_Clinic\csv_data\coherent-clinical-data-csv`
- **Runtime override:** `--data-dir <path>`
- **One-command run:** `python -m pipeline.run --data-dir <path>`
- **API start:** `uvicorn pipeline.api:app --reload`
- **Repo layout (target):**
  ```
  Dumroo_Clinic/
  ├── pipeline/
  │   ├── __init__.py
  │   ├── run.py          # CLI entry point
  │   ├── ingest.py       # Step 1: load + quarantine
  │   ├── normalize.py    # Step 2: dates, drugs, units, dedup
  │   ├── deidentify.py   # Step 3: pseudonymization + PII drop
  │   ├── query.py        # Step 4: cohort queries + research question
  │   ├── api.py          # FastAPI app
  │   ├── privacy_scan.py # PII leakage scanner (bonus)
  │   └── date_shift.py   # Per-patient date shifting (bonus)
  ├── tests/
  │   ├── conftest.py
  │   ├── test_bad_inputs.py
  │   └── test_date_shift.py
  ├── scripts/
  │   └── profile_data.py
  ├── data/               # .gitignored — place CSVs here
  ├── output/             # .gitignored — DuckDB + rejection logs
  ├── CONTEXT.md
  ├── AI_LOG.md
  ├── README.md
  ├── DESIGN.md
  ├── pyproject.toml
  └── .gitignore
  ```

---

## Dataset Profile Summary (aggregate only — no PII)

| File | Rows | Notes |
|---|---|---|
| patients.csv | 3,539 | Date cols: `BIRTHDATE`, `DEATHDATE` — format `YYYY-MM-DD` |
| conditions.csv | 35,874 | Date cols: `START`, `STOP` — format `YYYY-MM-DD`; 22,007 blank `STOP` (ongoing — legitimate) |
| medications.csv | 371,210 | Date cols: `START`, `STOP` — format `YYYY-MM-DDTHH:MM:SSZ`; 11,819 blank `STOP` (active — legitimate) |
| observations.csv | 1,480,409 | Date col: `DATE` — format `YYYY-MM-DDTHH:MM:SSZ`; 69,531 blank `ENCOUNTER` (legitimate) |
| **Total** | **1,891,032** | |

**Metformin strings (1 distinct):**
- `"24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"` — 28,065 rows
- Canonical generic name → `"metformin"`

**HbA1c (LOINC 4548-4) units:**
- `'%'`: 31,234 rows — only unit present; no `mmol/mol` conversion needed on this dataset (conversion code still implemented for unseen folders)

**Notable nulls:**
- `patients.DEATHDATE`: 2,000 (alive — legitimate)
- `patients.ZIP`: 1,660 (legitimate missing)
- `observations.ENCOUNTER`: 69,531 (legitimate)
- `medications.REASONCODE/REASONDESCRIPTION`: 83,270 each (legitimate — not all prescriptions have a reason)

---

## Locked Rules & Decisions

### Clinical Logic
- **Type 2 diabetes:** SNOMED `44054006` — count from any date
- **First metformin date:** earliest `START` calendar date where `DESCRIPTION` contains `"metformin"` (case-insensitive)
- **Age ≥ 18:** exact calendar age on first metformin date using Python `date` arithmetic (not days/365.25)
- **HbA1c qualifying test:** LOINC `4548-4`, value strictly `> 5.7`, unit `%`, calendar date strictly `>` first metformin date
- **Result:** distinct patient count

### Date Handling
- Strip all timestamps to calendar date `YYYY-MM-DD` using the date written — no timezone conversion
- Reject: non-calendar dates (e.g. `2026-02-30`), `STOP < START`, observation before patient `BIRTHDATE`
- Do NOT reject future dates (breaks per-patient date shifting)
- Blank `STOP` and blank `DEATHDATE` are legitimate — never quarantine them

### Drug Normalization
- Match: `DESCRIPTION` contains `"metformin"` (case-insensitive)
- Canonical name: `"metformin"`

### Unit Normalization
- HbA1c `mmol/mol` → `%`: `NGSP(%) = 0.09148 × IFCC(mmol/mol) + 2.152`
- HbA1c any other unit (e.g. `mg/dL`): quarantine as `INVALID_UNIT`
- Blank unit on numeric lab test: quarantine as `INVALID_UNIT`

### Deduplication Keys
- `patients`: `Id`
- `conditions`: `(PATIENT, CODE, START)`
- `medications`: `(PATIENT, CODE, START)`
- `observations`: `(PATIENT, CODE, DATE, VALUE)`
- Reason code: `EXACT_DUPLICATE`

### Quarantine Reason Codes
`ORPHAN_PATIENT` | `INVALID_DATE` | `IMPOSSIBLE_DATE_RANGE` | `NON_NUMERIC_VALUE` | `INVALID_UNIT` | `EXACT_DUPLICATE` | `MISSING_REQUIRED_KEY`

### Privacy
- Drop from `patients`: `FIRST`, `LAST`, `PREFIX`, `SUFFIX`, `MAIDEN`, `ADDRESS`, `CITY`, `STATE`, `COUNTY`, `ZIP`, `LAT`, `LON`, `BIRTHPLACE`, `SSN`, `DRIVERS`, `PASSPORT`, `Id`
- Pseudonymize patient ID across all 4 tables: HMAC-SHA256(original_id, runtime_salt) → hex[:16]
- Salt: passed via `--salt` CLI arg or `PIPELINE_SALT` env var — never committed
- Drop/pseudonymize `ENCOUNTER` in conditions, medications, observations
- Zero PII in rejection logs, API responses, stdout, test fixtures

### Suppression
- Count `< 10` (and `1–9`): `{"suppressed": true, "reason": "count below minimum threshold of 10"}`
- Count `== 0`: `{"count": 0}` (no singling-out risk)

### Row-Conservation Invariant
Per table: `raw_rows = clean_rows + quarantined_rows`  
(deduplication rows counted within quarantined under `EXACT_DUPLICATE`)

---

## Verified Numbers & Ledger
*(populated after each phase)*

| Table | Raw | Clean | Quarantined | Status |
|---|---|---|---|---|
| patients | 3,539 | 3,539 | 0 | ✓ |
| conditions | 35,874 | 35,874 | 0 | ✓ |
| medications | 371,210 | 371,140 | 70 (IMPOSSIBLE_DATE_RANGE: STOP < START) | ✓ |
| observations | 1,480,409 | 1,480,409 | 0 | ✓ |

**Research question answer:** 66 patients (verified by independent cross-check)
**Independent cross-check:** ✓ PASSED — both pipeline query and crosscheck.py return 66

---

## Verification Status
- [x] Profiling script run — `scripts/profile_data.py`
- [x] Scaffold created (`python -m pipeline.run --help` exits 0)
- [x] Ingestion & quarantine — 70 rows quarantined (medications STOP<START); all conservation checks pass
- [x] Normalization — 8,541 med dupes + 1,582 obs dupes removed; timestamps stripped; metformin normalized
- [x] De-identification — HMAC-SHA256 pseudonyms; zero PII columns remain
- [x] Query API + research question — **66 patients**; cross-check confirmed
- [x] Bad-input tests — **17/17 passing** (wrong unit, impossible date, orphan, suppression, SQL injection, row-conservation)
- [ ] Bonuses (date shifting + PII scanner)
- [ ] Docs & demo
- [ ] Docs & demo

---

## Next Step
**Phase 8 — Bonuses**
Files: `pipeline/date_shift.py`, `pipeline/privacy_scan.py`, `tests/test_date_shift.py`
(a) Per-patient deterministic date shifting — shift all dates by delta_p in [-365,+365], assert research question answer unchanged.
(b) PII leakage scanner — check all output tables and quarantine log for raw IDs, SSN patterns, banned columns.

---

## Last Updated
27 Dec 2026 — Phase 7 complete. All 17 bad-input tests pass. Two bugs fixed (TRY_STRPTIME for impossible dates; _raw_patient column reference in normalize). Full pipeline answer confirmed at 66. Starting bonuses.
