import csv
import json
from datetime import datetime, timezone
from pathlib import Path


# Project folders
project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
processed_folder = project_folder / "data" / "processed"
processed_folder.mkdir(parents=True, exist_ok=True)

# Input files
weather_file = (
    raw_folder
    / "historical_weather_germany_2019-12-31_to_2026-12-10.json"
)
load_file = (
    processed_folder
    / "actual_load_hourly_2020-01-01_to_2026-12-10.csv"
)
price_file = (
    processed_folder
    / "day_ahead_prices_hourly_2020-01-01_to_2026-12-10.csv"
)

# Output file
output_file = (
    processed_folder
    / "weather_energy_hourly_2020-01-01_to_2026-12-10.csv"
)


def read_energy_csv(file_path, value_column):
    """Read an energy CSV and return values indexed by UTC timestamp."""
    records = {}

    with file_path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)

        required_columns = {"timestamp_utc", value_column}
        if not required_columns.issubset(reader.fieldnames or []):
            raise ValueError(
                f"Unexpected columns in {file_path.name}: {reader.fieldnames}"
            )

        for row in reader:
            timestamp = row["timestamp_utc"]
            records[timestamp] = row[value_column]

    return records


def unix_time_to_utc(value):
    """Convert a Unix timestamp in seconds to an ISO UTC timestamp."""
    return (
        datetime.fromtimestamp(int(value), tz=timezone.utc)
        .isoformat(timespec="seconds")
    )


# Read actual load and day-ahead prices
print("Reading hourly actual load...")
actual_load = read_energy_csv(load_file, "actual_load_mw")

print("Reading hourly day-ahead prices...")
day_ahead_prices = read_energy_csv(
    price_file,
    "day_ahead_price_eur_mwh",
)

# Read the weather response
print("Reading historical weather for seven locations...")
with weather_file.open("r", encoding="utf-8") as file:
    weather_package = json.load(file)

# The weather file contains one hourly weather response per location.
weather_by_timestamp = {}

for location in weather_package["locations"]:
    location_name = location["location_name"]
    hourly = location["api_response"]["hourly"]

    # Open-Meteo returned Unix timestamps for each hourly record.
    timestamps = [unix_time_to_utc(value) for value in hourly["time"]]

    # Add each weather variable using the city name as a prefix.
    for variable, values in hourly.items():
        if variable == "time":
            continue

        column_name = f"{location_name.lower()}_{variable}"

        for timestamp, value in zip(timestamps, values):
            weather_by_timestamp.setdefault(timestamp, {})
            weather_by_timestamp[timestamp][column_name] = value


# Keep only timestamps covered by both energy datasets.
expected_weather_columns = {
    f"{location['location_name'].lower()}_{variable}"
    for location in weather_package["locations"]
    for variable in location["api_response"]["hourly"]
    if variable != "time"
}

energy_timestamps = {
    timestamp
    for timestamp in (set(actual_load) & set(day_ahead_prices))
    if actual_load[timestamp] not in ("", None)
    and day_ahead_prices[timestamp] not in ("", None)
}

energy_timestamps = {
    timestamp
    for timestamp in energy_timestamps
    if timestamp in weather_by_timestamp
    and all(
        weather_by_timestamp[timestamp].get(column) is not None
        for column in expected_weather_columns
    )
}

missing_weather = sorted(
    timestamp
    for timestamp in energy_timestamps
    if timestamp not in weather_by_timestamp
)

if missing_weather:
    raise ValueError(
        f"Weather is missing for {len(missing_weather)} energy timestamps. "
        f"First missing timestamp: {missing_weather[0]}"
    )

# Build the output columns.
weather_columns = sorted(
    {
        column
        for timestamp in energy_timestamps
        for column in weather_by_timestamp[timestamp]
    }
)

fieldnames = [
    "timestamp_utc",
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
    *weather_columns,
]

# Write the aligned dataset in chronological order.
print("Joining the datasets and writing the output CSV...")
with output_file.open("w", encoding="utf-8", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=fieldnames)
    writer.writeheader()

    for timestamp in sorted(energy_timestamps):
        row = {
            "timestamp_utc": timestamp,
            "actual_load_mw": actual_load[timestamp],
            "day_ahead_price_eur_mwh": day_ahead_prices[timestamp],
        }
        row.update(weather_by_timestamp[timestamp])
        writer.writerow(row)

print(f"Aligned hourly records: {len(energy_timestamps):,}")
print(f"Weather feature columns: {len(weather_columns)}")
print(f"Total columns: {len(fieldnames)}")
print(f"Combined dataset saved to: {output_file}")