# Design Document — Mini Clinical Data Platform
**Dumroo Hackathon 2026 · Problem 3 · Healthcare**

---

## 1. Architecture

The pipeline is a single-process, five-step Python program backed by DuckDB.

```
CSV files on disk
      │
      ▼
┌─────────────┐    ┌─────────────┐    ┌──────────────┐    ┌────────────┐
│  1. Ingest  │───▶│ 2. Normalize│───▶│ 3. De-identify│───▶│  4. Query  │
│  + Quarant. │    │  + Dedup    │    │  + PII drop  │    │  + API     │
└─────────────┘    └─────────────┘    └──────────────┘    └────────────┘
      │                   │                                      │
      ▼                   ▼                                      ▼
 quarantine table    rule-impact log                   FastAPI HTTP server
 (DuckDB)            (stdout)                          (aggregate only)
```

**Key design choices:**

- **DuckDB as the single store.** All four tables live in one `.duckdb` file. No Postgres, no Docker, no network dependencies. Judges can run everything with one command on any machine that has Python.
- **All-varchar ingest, then typed processing.** `read_csv(all_varchar=true)` prevents pandas-style type coercion from silently mangling IDs (leading zeros, UUIDs) or misreading date strings as timestamps. Types are enforced after validation.
- **DuckDB bulk operations, not Python loops.** All validation, quarantine, pseudonymisation, and date shifting are done via SQL. Python only handles logic that requires a lookup table (pseudonym map, date offsets) built from 3,539 patients — never iterating 1.4M rows in Python.
- **Deterministic runtime.** Zero LLM calls, zero external APIs, zero randomness at runtime. Same input always produces the same output for the same salt.

---

## 2. Normalization Rules & Row-Impact Counts

| # | Rule | Rows affected |
|---|---|---|
| 1a | `medications` START/STOP: strip `YYYY-MM-DDTHH:MM:SSZ` → `YYYY-MM-DD` | 371,140 |
| 1b | `observations` DATE: strip timestamp → calendar date | 1,480,409 |
| 2 | Metformin DESCRIPTION → canonical `'metformin'` (1 distinct string found) | 28,065 |
| 3 | HbA1c `mmol/mol` → `%` via NGSP formula `0.09148 × x + 2.152` | 0 (none in this dataset) |
| 4 | HbA1c incompatible unit → quarantine `INVALID_UNIT` | 0 (none in this dataset) |
| 5 | HbA1c blank unit on numeric rows → quarantine `INVALID_UNIT` | 0 |
| 6a | `medications` dedup on `(PATIENT, CODE, START)` → `EXACT_DUPLICATE` | 8,541 |
| 6b | `observations` dedup on `(PATIENT, CODE, DATE, VALUE)` → `EXACT_DUPLICATE` | 1,582 |

**Quarantine summary (ingestion + normalization):**

| Table | Reason | Count |
|---|---|---|
| medications | `IMPOSSIBLE_DATE_RANGE` (STOP < START) | 70 |
| medications | `EXACT_DUPLICATE` | 8,541 |
| observations | `EXACT_DUPLICATE` | 1,582 |

**Row conservation per table:**

| Table | Raw | Clean | Quarantined | Check |
|---|---|---|---|---|
| patients | 3,539 | 3,539 | 0 | ✓ |
| conditions | 35,874 | 35,874 | 0 | ✓ |
| medications | 371,210 | 362,599 | 8,611 | ✓ |
| observations | 1,480,409 | 1,478,827 | 1,582 | ✓ |

---

## 3. Privacy & De-identification

**Direct identifiers dropped from `patients`:**
`FIRST`, `LAST`, `PREFIX`, `SUFFIX`, `MAIDEN`, `ADDRESS`, `CITY`, `STATE`, `COUNTY`, `ZIP`, `LAT`, `LON`, `BIRTHPLACE`, `SSN`, `DRIVERS`, `PASSPORT`, `Id`

**Patient ID pseudonymisation:**
`pseudo_id = HMAC-SHA256(raw_id, salt)[:16 hex chars]`

- Applied consistently across all four tables via a DuckDB TEMP TABLE + SQL JOIN
- Salt is passed at runtime via `--salt` or `PIPELINE_SALT` env var — never committed
- One-way: cannot recover raw ID from pseudo_id without the salt
- Stable: same raw_id + same salt always produces the same pseudo_id

**`ENCOUNTER` column** dropped from all three dependent tables (not needed for any query).

**Automated PII leakage scanner** runs as the final pipeline step:
1. Checks all output tables for banned column names
2. Scans all VARCHAR columns for SSN patterns (`NNN-NN-NNNN`)
3. Scans patient-key columns (`pseudo_id`, `pseudo_patient`) for raw Coherent UUID patterns

---

## 4. Suppression & Query Safety

| Count | Response |
|---|---|
| `0` | `{"count": 0}` — zero is safe; no one can be singled out from an empty set |
| `1–9` | `{"suppressed": true, "reason": "count below minimum threshold of 10"}` |
| `≥ 10` | `{"count": N}` |

**SQL injection defence:** all filter values pass through `_safe()` which rejects any string containing `'`, `"`, `;`, `--`, or `/*` before the value reaches a query.

---

## 5. Differencing-Attack Defence (written, not coded)

A differencing attack exploits the fact that `count(A) - count(A AND NOT B) = 1` can reveal a single individual even when both counts are individually above the suppression threshold.

**Defence layers (documented; complementary suppression not fully coded):**

1. **Minimum cell size (implemented).** Any count below 10 is suppressed uniformly. An attacker must control both queries so both counts are ≥ 10, limiting resolution.

2. **Complementary suppression (design only).** When a primary cell is suppressed, all complementary cells that could be used to derive it must also be suppressed. For example, if `count(diabetes AND metformin) = 8` is suppressed, then `count(diabetes)` and `count(metformin)` should also be suppressed if their difference would reveal the 8.

3. **Query auditing (design only).** A per-session log of all filter combinations issued. If two queries together imply a cell of size < 10, the second query is blocked. Requires stateful session tracking.

4. **Restricted filter sets (design only).** Limit the number of simultaneously active filter dimensions (e.g. max 3 filters per query) to bound the combinatorial attack surface.

5. **Differential privacy (design only).** Add calibrated Laplace or Gaussian noise with privacy budget `ε` to all counts before returning them. Requires choosing an `ε` that balances utility and privacy — out of scope for this 24-hour challenge but the correct long-term solution for a production system.

**How `count = 0` is handled:** Zero is returned as-is. An attacker cannot distinguish "0 patients in this hospital with condition X" from any other empty-set query — no individual is at risk.

---

## 6. Bonus Features

### Per-patient date shifting
Every date/timestamp for patient `p` across all four tables is shifted by a stable integer offset `Δp ∈ [-365, +365]` derived as:
```
seed  = int(SHA256(pseudo_id).hexdigest()[:8], 16)
delta = (seed % 731) - 365
```
All relative temporal differences within a patient are preserved (same `Δp` applied to all dates). The research question answer is **identical** with shifting on and off — verified by `tests/test_date_shift.py::test_research_answer_unchanged_after_shift`.

### Automated PII leakage scanner
Runs after every pipeline execution. Checks banned column names, SSN regex (`NNN-NN-NNNN`), and raw UUID patterns in patient-key columns. Halts loudly with `RuntimeError` on any finding. Idea came from the AGENTS.md requirement to "include a check over all output tables and API responses verifying zero raw patient IDs."

---

## 7. Limits & What Was Left Out

| Item | Decision |
|---|---|
| RxNorm API enrichment | Not used. Substring match on `DESCRIPTION` is sufficient for this dataset (1 distinct metformin string). The API + local cache approach adds complexity and a network dependency for no benefit here. |
| Observation-before-BIRTHDATE check | Date shifting makes this check unsound (shifted dates can legitimately precede original BIRTHDATE). Quarantined at ingest only for structurally invalid dates (unparseable, STOP < START). |
| Complementary suppression, query auditing, differential privacy | Documented above (§5) but not coded — the problem statement explicitly says "you don't need to code that part." |
| FastAPI authentication | No auth layer — out of scope for a local demo. A production deployment would add OAuth2 / API keys. |
| Schema-drift validation on unseen folders | Not implemented. The pipeline will raise on missing required columns but does not validate column types against an expected schema file. |

---

## 8. AI Log

See `AI_LOG.md` for the full log. Summary:

**AI was used for:** generating all pipeline code, tests, and documentation from the AGENTS.md spec and PDF problem statement.

**What AI got wrong (6 bugs found and fixed):**

| # | Bug | Fix |
|---|---|---|
| 1 | Assumed wrong default data path | Corrected after user confirmed actual path |
| 2 | Used Python `fetchall()` for 1.4M-row pseudonymisation → 120s timeout | Rewrote using DuckDB SQL JOIN on a TEMP TABLE |
| 3 | `TRY_CAST(strptime(...))` raises hard exception on `2026-02-30` instead of NULL | Switched to `TRY_STRPTIME(...)` |
| 4 | Referenced column `PATIENT` in normalize.py quarantine INSERT (should be `_raw_patient`) | Fixed column name |
| 5 | PII scanner UUID regex ran on ALL VARCHAR columns, flagging `PAYER` as a false positive | Scoped UUID check to patient-key columns only |
| 6 | `mkdir()` without `parents=True` failed on Windows nested tmp paths in tests | Added `parents=True, exist_ok=True` |

**What was rejected:**
- Python-side row iteration for pseudonymisation (too slow)
- UUID scan on all columns (too broad — false positives on PAYER UUIDs)
