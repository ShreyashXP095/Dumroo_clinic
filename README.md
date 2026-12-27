# Mini Clinical Data Platform — Dumroo Hackathon 2026

> **One command to run the full pipeline on any data folder.**

## Setup

```bash
# 1. Clone the repo
git clone <repo-url>
cd Dumroo_Clinic

# 2. Create a virtual environment and install dependencies
python -m venv .venv
source .venv/Scripts/activate   # Git Bash on Windows
pip install -e ".[dev]"

# 3. Place the unzipped data folder at:
#    csv_data/coherent-clinical-data-csv/
#    (or pass --data-dir to override)
```

## Run the Pipeline

```bash
python -m pipeline.run \
  --data-dir csv_data/coherent-clinical-data-csv \
  --output-dir output \
  --salt "your-secret-salt"
```

**With per-patient date shifting (bonus):**
```bash
python -m pipeline.run \
  --data-dir csv_data/coherent-clinical-data-csv \
  --output-dir output \
  --salt "your-secret-salt" \
  --date-shift
```

## Start the Query API

```bash
uvicorn pipeline.api:app --reload
# API docs: http://127.0.0.1:8000/docs
```

## Run Tests

```bash
pytest tests/ -v
```

## Research Question

> How many patients aged 18 or over when they started metformin, with type 2 diabetes,
> had at least one HbA1c above 5.7% after their first metformin date?

Hit `GET /research-question` after running the pipeline, or read the count printed at the end of the pipeline run.

## Privacy

- All direct identifiers (name, address, SSN, patient ID) are pseudonymized or dropped before any output.
- No individual patient records are ever returned by the API.
- Counts below 10 are suppressed.

## Data Source

Coherent Data Set, MITRE, CC BY 4.0. Synthetic patients only.
