import csv
import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


project = Path(__file__).resolve().parent.parent
raw = project / "data" / "raw"
processed = project / "data" / "processed"

berlin = ZoneInfo("Europe/Berlin")
utc = timezone.utc

checks = [
    (
        "Actual load",
        processed / "actual_load_hourly_2020-01-01_to_2026-12-10.csv",
        ["actual_load_mw"],
    ),
    (
        "Day-ahead price",
        processed / "day_ahead_prices_hourly_2020-01-01_to_2026-12-10.csv",
        ["day_ahead_price_eur_mwh"],
    ),
    (
        "Aligned energy/weather",
        processed / "weather_energy_hourly_2020-01-01_to_2026-12-10.csv",
        None,
    ),
    (
        "Generation",
        processed / "actual_generation_by_type_hourly_2020-01-01_to_2026-12-10.csv",
        None,
    ),
]

days_to_check = [date(2026, 11, 21), date(2026, 12, 10)]


def parse_timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(utc)


def expected_utc_hours(local_day):
    local_start = datetime.combine(local_day, time.min, tzinfo=berlin)
    return {
        (local_start + timedelta(hours=i)).astimezone(utc)
        for i in range(24)
    }


print("CSV coverage")
csv_timestamps = {}

for label, path, value_columns in checks:
    if not path.exists():
        print(f"\n{label}: FILE NOT FOUND: {path.name}")
        continue

    with path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        rows = list(reader)

    timestamps = {}
    for row in rows:
        try:
            timestamps[parse_timestamp(row["timestamp_utc"])] = row
        except (KeyError, TypeError, ValueError):
            continue

    csv_timestamps[label] = timestamps
    ordered = sorted(timestamps)

    print(f"\n{label}: {len(rows):,} rows")
    if ordered:
        print(f"  First: {ordered[0].astimezone(berlin)}")
        print(f"  Last:  {ordered[-1].astimezone(berlin)}")

    for local_day in days_to_check:
        expected = expected_utc_hours(local_day)
        present = expected & set(timestamps)

        if value_columns:
            usable = {
                ts for ts in present
                if all(timestamps[ts].get(column, "").strip() for column in value_columns)
            }
        else:
            usable = present

        missing = sorted(expected - usable)
        missing_local_hours = [
            ts.astimezone(berlin).strftime("%H:%M")
            for ts in missing
        ]

        print(
            f"  {local_day}: usable hours {len(usable)}/24; "
            f"missing local hours: {missing_local_hours or 'none'}"
        )


weather_path = (
    raw / "historical_weather_germany_2019-12-31_to_2026-12-10.json"
)

print("\nWeather JSON")
if not weather_path.exists():
    print(f"FILE NOT FOUND: {weather_path.name}")
else:
    package = json.loads(weather_path.read_text(encoding="utf-8"))
    complete_weather_hours = set()

    for local_day in days_to_check:
        expected = expected_utc_hours(local_day)
        counts = {ts: 0 for ts in expected}

        for location in package["locations"]:
            hourly = location["api_response"]["hourly"]
            variables = [key for key in hourly if key != "time"]

            for index, epoch in enumerate(hourly["time"]):
                ts = datetime.fromtimestamp(epoch, tz=utc)
                if ts not in expected:
                    continue

                complete = all(
                    hourly[name][index] is not None
                    for name in variables
                )
                if complete:
                    counts[ts] += 1

        usable = {ts for ts, count in counts.items() if count == 7}
        complete_weather_hours.update(usable)
        missing = sorted(expected - usable)
        missing_local_hours = [
            ts.astimezone(berlin).strftime("%H:%M")
            for ts in missing
        ]

        print(
            f"{local_day}: complete across seven locations "
            f"{len(usable)}/24; missing local hours: "
            f"{missing_local_hours or 'none'}"
        )