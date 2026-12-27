# AI_LOG.md — Honest Hackathon AI Log (Dumroo 2026)
> Required submission artifact. Log what AI was used for, every mistake or wrong assumption it made, and what was changed or rejected. Never fabricate entries — log real events as they happen.

---

## What AI Was Used For
- Generating the full pipeline codebase from the AGENTS.md spec and PDF problem statement
- Writing the read-only profiling script
- Designing the phased build plan
- Drafting CONTEXT.md, README.md, DESIGN.md

---

## Mistakes, Wrong Assumptions & Fixes

| # | Phase | What AI Got Wrong / Assumed | What Was Changed |
|---|---|---|---|
| 1 | Phase 0 | AI initially assumed data was at `D:\Dumroo_Clinic\data\coherent-clinical-data-csv` based on the agreed convention. Actual path was `D:\Dumroo_Clinic\csv_data\coherent-clinical-data-csv`. | Corrected path after user confirmation. |

---

## Rejected Designs
*(none yet)*

---

## Notes
- All clinical logic, deduplication keys, suppression rules, and privacy decisions were reviewed and approved by the developer before implementation.
