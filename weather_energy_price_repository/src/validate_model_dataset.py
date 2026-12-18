import csv
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path


project_folder = Path(__file__).resolve().parent.parent
dataset_file = (
    project_folder
    / "data"
    / "processed"
    / "weather_energy_hourly_2020-01-01_to_2026-11-19.csv"
)

timestamps = []
blank_cells = Counter()

with dataset_file.open("r", encoding="utf-8-sig", newline="") as file:
    reader = csv.DictReader(file)
    columns = reader.fieldnames or []

    required_columns = {
        "timestamp_utc",
        "actual_load_mw",
        "day_ahead_price_eur_mwh",
    }
    missing_columns = required_columns - set(columns)

    if missing_columns:
        raise ValueError(f"Required columns are missing: {sorted(missing_columns)}")

    for row in reader:
        timestamp = row["timestamp_utc"]
        timestamps.append(timestamp)

        for column, value in row.items():
            if value is None or not value.strip():
                blank_cells[column] += 1


# Expected UTC hours for German calendar years 2020 through 2025.
expected_start = datetime(2019, 12, 31, 23, tzinfo=timezone.utc)
expected_count = 60_337
expected_timestamps = {
    (expected_start + timedelta(hours=hour)).isoformat(timespec="seconds")
    for hour in range(expected_count)
}

timestamp_counts = Counter(timestamps)
duplicates = {
    timestamp: count
    for timestamp, count in timestamp_counts.items()
    if count > 1
}
actual_timestamps = set(timestamps)
missing_timestamps = expected_timestamps - actual_timestamps
unexpected_timestamps = actual_timestamps - expected_timestamps

print(f"Rows: {len(timestamps):,}")
print(f"Columns: {len(columns)}")
print(f"Duplicate timestamps: {len(duplicates):,}")
print(f"Expected timestamps missing: {len(missing_timestamps):,}")
print(f"Unexpected timestamps: {len(unexpected_timestamps):,}")

if timestamps:
    print(f"First timestamp: {min(timestamps)}")
    print(f"Last timestamp:  {max(timestamps)}")

print("\nBlank cells by column:")
if blank_cells:
    for column, count in sorted(blank_cells.items()):
        print(f"  {column}: {count:,}")
else:
    print("  None")

if (
    len(timestamps) == expected_count
    and not duplicates
    and not missing_timestamps
    and not unexpected_timestamps
):
    print("\nTimestamp coverage check: PASSED")
else:
    print("\nTimestamp coverage check: NEEDS REVIEW")