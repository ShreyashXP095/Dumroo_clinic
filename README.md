# Mini Clinical Data Platform
**Dumroo Hackathon 2026 — Problem 3 · Healthcare**

🔗 **Repository:** https://github.com/ShreyashXP095/Dumroo_clinic

> A deterministic, privacy-preserving pipeline that ingests raw synthetic patient records,
> cleans and de-identifies them, and exposes aggregate-only query endpoints.
> No LLMs. No external APIs. One command to run.

---

## Quick Start

### 1 — Clone & install

```bash
git clone https://github.com/ShreyashXP095/Dumroo_clinic.git
cd Dumroo_clinic

python -m venv .venv
source .venv/Scripts/activate    # Git Bash on Windows
pip install -e ".[dev]"
```

### 2 — Place the data

Unzip the Coherent dataset so the folder layout is:

```
Dumroo_Clinic/
└── csv_data/
    └── coherent-clinical-data-csv/
        ├── patients.csv
        ├── conditions.csv
        ├── medications.csv
        └── observations.csv
```

### 3 — Run the full pipeline (one command)

```bash
python -m pipeline.run \
  --data-dir csv_data/coherent-clinical-data-csv \
  --output-dir output \
  --salt "your-secret-salt"
```

The pipeline prints progress for all five steps and ends with:

```
>>> Research question answer: 66 patients
PII leakage scan PASSED
Pipeline complete. Database written to: output/clinical.duckdb
```

**With per-patient date shifting (optional bonus):**

```bash
python -m pipeline.run \
  --data-dir csv_data/coherent-clinical-data-csv \
  --output-dir output \
  --salt "your-secret-salt" \
  --date-shift
```

The answer remains **66** — date shifting preserves all relative temporal orderings.

---

## Pipeline Steps

| Step | Module | What it does |
|---|---|---|
| 1 — Ingest | `pipeline/ingest.py` | Bulk-loads all 4 CSVs into DuckDB; quarantines bad rows with reason codes; asserts row-conservation per table |
| 2 — Normalize | `pipeline/normalize.py` | Strips timestamps to `YYYY-MM-DD`; normalises metformin names; converts HbA1c `mmol/mol→%`; deduplicates with explicit keys; emits rule-impact counts |
| 3 — De-identify | `pipeline/deidentify.py` | Drops all direct identifiers; replaces patient IDs with HMAC-SHA256 pseudonyms (runtime salt) across all 4 tables |
| 3b — Date shift | `pipeline/date_shift.py` | Shifts every date per patient by a stable `SHA256`-seeded offset in `[-365, +365]` days (optional `--date-shift`) |
| 4 — Query | `pipeline/query.py` | Runs the research question; applies `<10` suppression |
| 5 — PII scan | `pipeline/privacy_scan.py` | Scans all output tables for banned columns, SSN patterns, and raw patient UUIDs |

---

## Start the Query API

```bash
uvicorn pipeline.api:app --reload
```

Open **http://127.0.0.1:8000/docs** for the interactive Swagger UI.

Key endpoints:

| Endpoint | Description |
|---|---|
| `GET /health` | Liveness check + DB-ready flag |
| `GET /research-question` | Returns the hackathon research question answer |
| `GET /cohort/count` | Filter by SNOMED, drug name, RxNorm, or LOINC + threshold |

All endpoints return aggregate counts only. Counts `1–9` are suppressed. Count `0` returns `{"count": 0}`.

---

## Run Tests

```bash
pytest tests/ -v
```

**24 tests, 0 failures:**

| Suite | Tests | Coverage |
|---|---|---|
| `TestWrongUnit` | 3 | mmol/mol conversion, mg/dL quarantine, % passthrough |
| `TestImpossibleDates` | 3 | Feb-30, STOP\<START, DEATHDATE\<BIRTHDATE |
| `TestOrphanPatient` | 4 | Unknown PATIENT in all 3 dependent tables + clean-row conservation |
| `TestPrivacyAndSuppression` | 5 | Singling-out (count=1), zero count, threshold=9, SQL injection rejection |
| `TestRowConservation` | 1 | Mixed bad rows across all 4 tables simultaneously |
| `TestDateShift` | 7 | Research answer invariant, determinism, range, row counts, NULL preservation, ordering |

---

## Run the Independent Cross-Check

```bash
python scripts/crosscheck.py --db output/clinical.duckdb
```

Runs a flat, independent SQL query against the processed DB — separate logic from `pipeline/query.py`. Must return the same count.

---

## Research Question

> **How many patients aged 18 or over when they started metformin, with type 2 diabetes,
> had at least one HbA1c above 5.7% after their first metformin date?**

**Answer: 66 patients**

Clinical rules applied:
- Type 2 diabetes: SNOMED `44054006` — counted from any date
- First metformin date: earliest `START` where description contains `"metformin"` (case-insensitive)
- Age ≥ 18: exact calendar age on first metformin date (year arithmetic, not days/365.25)
- HbA1c: LOINC `4548-4`, value **strictly > 5.7**, unit `%`, date **strictly >** first metformin date
- Result: **distinct patient count** (not row count)

---

## Privacy Guarantees

- All direct identifiers (name, address, SSN, DOB is retained as age-relevant but shifted, raw patient ID) are dropped or pseudonymised before any output
- Patient IDs replaced with `HMAC-SHA256(raw_id, salt)[:16]` — stable, one-way, salt never committed
- API never returns individual patient records
- Counts `1–9` suppressed uniformly; `0` returned as-is
- Automated PII leakage scanner runs on every pipeline execution

---

## Project Structure

```
Dumroo_Clinic/
├── pipeline/
│   ├── run.py           # CLI entry point (one command)
│   ├── ingest.py        # Step 1: load + quarantine
│   ├── normalize.py     # Step 2: dates, drugs, units, dedup
│   ├── deidentify.py    # Step 3: pseudonymization + PII drop
│   ├── date_shift.py    # Bonus: per-patient date shifting
│   ├── query.py         # Research question + cohort counts
│   ├── api.py           # FastAPI aggregate-only endpoints
│   └── privacy_scan.py  # Bonus: PII leakage scanner
├── tests/
│   ├── conftest.py          # Shared synthetic fixtures
│   ├── test_bad_inputs.py   # 17 bad-input tests
│   └── test_date_shift.py   # 7 date-shift tests
├── scripts/
│   ├── profile_data.py  # Read-only dataset profiler
│   └── crosscheck.py    # Independent SQL cross-check
├── DESIGN.md            # Architecture, limits, privacy defence, AI log
├── AI_LOG.md            # Honest log of AI mistakes and fixes
├── CONTEXT.md           # Living project context (single source of truth)
├── pyproject.toml
└── .gitignore           # Excludes all data, DB files, secrets
```

---

## Data Source

Coherent Data Set, MITRE, CC BY 4.0. Synthetic patients only. Not included in this repository.
