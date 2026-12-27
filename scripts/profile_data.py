"""
profile_data.py — Read-only dataset profiler.
Outputs only aggregate statistics: headers, row counts, null counts,
date format samples (first 3 distinct non-null values, no PII rows),
distinct (CODE, UNITS) pairs for LOINC 4548-4, and metformin description strings.
Never prints raw patient rows, names, SSNs, or identifiers.
"""

import argparse
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# Columns that must be read as strings to prevent type coercion
STRING_COLS = {"Id", "PATIENT", "CODE", "ENCOUNTER", "SSN", "DRIVERS", "PASSPORT", "ZIP"}

DATE_COLS = {
    "patients": ["BIRTHDATE", "DEATHDATE"],
    "conditions": ["START", "STOP"],
    "medications": ["START", "STOP"],
    "observations": ["DATE"],
}

FILES = ["patients", "conditions", "medications", "observations"]


def sniff_formats(values: list[str]) -> list[str]:
    """Return up to 3 distinct non-empty date/timestamp format samples (no PII)."""
    patterns = []
    seen = set()
    for v in values:
        v = v.strip()
        if not v:
            continue
        # Redact to format shape only: 2024-07-15T10:30:00Z → YYYY-MM-DDTHH:MM:SSZ
        shape = re.sub(r"\d", "N", v)
        if shape not in seen:
            seen.add(shape)
            patterns.append(shape)
        if len(patterns) >= 3:
            break
    return patterns


def profile_file(path: Path, name: str) -> dict:
    result = {
        "file": path.name,
        "row_count": 0,
        "headers": [],
        "null_counts": defaultdict(int),
        "date_format_samples": {},
        "metformin_descriptions": Counter(),   # medications only
        "hba1c_units": Counter(),              # observations only
        "date_sample_values": defaultdict(list),
    }

    date_cols = DATE_COLS.get(name, [])

    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        result["headers"] = list(reader.fieldnames or [])

        for row in reader:
            result["row_count"] += 1

            # Null counts
            for col, val in row.items():
                if val is None or val.strip() == "":
                    result["null_counts"][col] += 1

            # Date format samples (collect raw values for sniffing — no PII)
            for col in date_cols:
                val = row.get(col, "").strip()
                if val and len(result["date_sample_values"][col]) < 20:
                    result["date_sample_values"][col].append(val)

            # Metformin description strings (medications only)
            if name == "medications":
                desc = row.get("DESCRIPTION", "")
                if "metformin" in desc.lower():
                    result["metformin_descriptions"][desc] += 1

            # HbA1c (LOINC 4548-4) CODE+UNITS pairs (observations only)
            if name == "observations":
                code = row.get("CODE", "").strip()
                if code == "4548-4":
                    unit = row.get("UNITS", "").strip()
                    result["hba1c_units"][unit] += 1

    # Convert date sample values to format shapes
    for col, vals in result["date_sample_values"].items():
        result["date_format_samples"][col] = sniff_formats(vals)

    return result


def print_profile(profile: dict) -> None:
    name = profile["file"]
    print(f"\n{'='*60}")
    print(f"FILE: {name}  |  ROWS: {profile['row_count']:,}")
    print(f"{'='*60}")
    print(f"  Headers ({len(profile['headers'])}): {', '.join(profile['headers'])}")

    print("  Null counts (non-zero only):")
    nulls = {k: v for k, v in profile["null_counts"].items() if v > 0}
    if nulls:
        for col, cnt in sorted(nulls.items(), key=lambda x: -x[1]):
            print(f"    {col}: {cnt:,}")
    else:
        print("    (none)")

    if profile["date_format_samples"]:
        print("  Date format samples (shape only, no values):")
        for col, shapes in profile["date_format_samples"].items():
            print(f"    {col}: {shapes}")

    if profile["metformin_descriptions"]:
        print(f"  Metformin description strings ({len(profile['metformin_descriptions'])} distinct):")
        for desc, cnt in sorted(profile["metformin_descriptions"].items(), key=lambda x: -x[1]):
            print(f"    [{cnt:>6}]  {desc}")

    if profile["hba1c_units"]:
        print("  HbA1c (LOINC 4548-4) UNITS distribution:")
        for unit, cnt in profile["hba1c_units"].most_common():
            print(f"    {unit!r}: {cnt:,}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only dataset profiler — aggregate stats only.")
    parser.add_argument(
        "--data-dir",
        default=r"D:\Dumroo_Clinic\data\coherent-clinical-data-csv",
        help="Path to the coherent-clinical-data-csv folder.",
    )
    args = parser.parse_args()
    data_dir = Path(args.data_dir)

    if not data_dir.exists():
        print(f"ERROR: data-dir not found: {data_dir}", file=sys.stderr)
        sys.exit(1)

    total_rows = 0
    for name in FILES:
        csv_path = data_dir / f"{name}.csv"
        if not csv_path.exists():
            print(f"WARNING: {csv_path} not found — skipping.", file=sys.stderr)
            continue
        profile = profile_file(csv_path, name)
        print_profile(profile)
        total_rows += profile["row_count"]

    print(f"\n{'='*60}")
    print(f"TOTAL ROWS ACROSS ALL FILES: {total_rows:,}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
