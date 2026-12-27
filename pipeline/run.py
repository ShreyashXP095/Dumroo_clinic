"""
run.py — CLI entry point.
Usage: python -m pipeline.run --data-dir <path> [--salt <secret>] [--date-shift]
"""

import argparse
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Mini Clinical Data Platform — full pipeline runner."
    )
    p.add_argument(
        "--data-dir",
        required=True,
        type=Path,
        help="Path to the coherent-clinical-data-csv folder.",
    )
    p.add_argument(
        "--output-dir",
        default="output",
        type=Path,
        help="Directory for DuckDB file and rejection log (default: ./output).",
    )
    p.add_argument(
        "--salt",
        default=None,
        help="HMAC salt for pseudonymization. Falls back to PIPELINE_SALT env var.",
    )
    p.add_argument(
        "--date-shift",
        action="store_true",
        help="Enable per-patient deterministic date shifting (bonus feature).",
    )
    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    # Validate data dir
    if not args.data_dir.exists():
        print(f"ERROR: --data-dir not found: {args.data_dir}", file=sys.stderr)
        sys.exit(1)

    # Resolve salt
    import os
    salt = args.salt or os.environ.get("PIPELINE_SALT", "")
    if not salt:
        print(
            "WARNING: No --salt provided and PIPELINE_SALT not set. "
            "Using empty salt — set a value for production use.",
            file=sys.stderr,
        )

    args.output_dir.mkdir(parents=True, exist_ok=True)
    db_path = args.output_dir / "clinical.duckdb"

    # Always start fresh — idempotent pipeline
    if db_path.exists():
        db_path.unlink()
        print(f"  Removed existing DB at {db_path}")

    print(f"[1/5] Ingesting data from {args.data_dir} ...")
    from pipeline.ingest import run_ingestion
    run_ingestion(args.data_dir, db_path)

    print("[2/5] Normalizing ...")
    from pipeline.normalize import run_normalization
    run_normalization(db_path)

    print("[3/5] De-identifying ...")
    from pipeline.deidentify import run_deidentify
    run_deidentify(db_path, salt)

    if args.date_shift:
        print("[3b] Applying per-patient date shifting ...")
        from pipeline.date_shift import run_date_shift
        run_date_shift(db_path)

    print("[4/5] Running research question ...")
    from pipeline.query import research_question
    import duckdb
    con = duckdb.connect(str(db_path))
    result = research_question(con)
    con.close()
    if "suppressed" in result:
        print(f"\n>>> Research question answer: SUPPRESSED (count < 10)\n")
    else:
        print(f"\n>>> Research question answer: {result['count']} patients\n")

    print("[5/5] Running PII leakage scan ...")
    from pipeline.privacy_scan import run_scan
    run_scan(db_path)

    print("Pipeline complete. Database written to:", db_path)


if __name__ == "__main__":
    main()
