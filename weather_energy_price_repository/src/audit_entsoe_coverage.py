import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"

berlin = ZoneInfo("Europe/Berlin")
start_utc = datetime(2020, 1, 1, tzinfo=berlin).astimezone(timezone.utc)
end_utc = datetime(2026, 1, 1, tzinfo=berlin).astimezone(timezone.utc)

expected_timestamps = set()
timestamp = start_utc
while timestamp < end_utc:
    expected_timestamps.add(timestamp)
    timestamp += timedelta(minutes=15)

months = [
    f"{year}{month:02d}"
    for year in range(2020, 2026)
    for month in range(1, 13)
]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


def read_quarter_hour_values(dataset_name, value_tag):
    values_by_timestamp = defaultdict(list)
    missing_files = []

    for month in months:
        file_path = raw_folder / f"entsoe_{dataset_name}_{month}.xml"

        if not file_path.exists():
            missing_files.append(month)
            continue

        root = ET.parse(file_path).getroot()

        for period in root.iter():
            if local_name(period.tag) != "Period":
                continue

            if find_text(period, "resolution") != "PT15M":
                continue

            start_text = find_text(period, "start")
            period_start = datetime.fromisoformat(
                start_text.replace("Z", "+00:00")
            )

            for point in period.iter():
                if local_name(point.tag) != "Point":
                    continue

                position = int(find_text(point, "position"))
                value_text = find_text(point, value_tag)

                if value_text is None:
                    continue

                point_time = period_start + timedelta(
                    minutes=15 * (position - 1)
                )
                values_by_timestamp[point_time].append(float(value_text))

    return values_by_timestamp, missing_files


def report(dataset_name, value_tag):
    values, missing_files = read_quarter_hour_values(
        dataset_name, value_tag
    )

    in_range = {
        timestamp: numbers
        for timestamp, numbers in values.items()
        if timestamp in expected_timestamps
    }
    found_timestamps = set(in_range)
    missing_timestamps = expected_timestamps - found_timestamps

    duplicate_occurrences = sum(
        len(numbers) - 1 for numbers in in_range.values()
    )
    conflicting_duplicates = {
        timestamp: numbers
        for timestamp, numbers in in_range.items()
        if len(set(numbers)) > 1
    }
    outside_range = sorted(
        timestamp for timestamp in values
        if timestamp not in expected_timestamps
    )

    print(f"\n{dataset_name}")
    print(f"Expected intervals: {len(expected_timestamps):,}")
    print(f"Unique intervals found in range: {len(found_timestamps):,}")
    print(f"Duplicate occurrences in range: {duplicate_occurrences:,}")
    print(f"Missing intervals: {len(missing_timestamps):,}")
    print(f"Conflicting duplicate timestamps: {len(conflicting_duplicates):,}")
    print(f"Unique timestamps outside range: {len(outside_range):,}")
    print(f"Months with missing XML files: {missing_files or 'none'}")

    if missing_timestamps:
        print("First missing timestamps:")
        for item in sorted(missing_timestamps)[:10]:
            print(f"  {item.isoformat()}")

    if conflicting_duplicates:
        print("First conflicting duplicates:")
        for item, numbers in sorted(conflicting_duplicates.items())[:10]:
            print(f"  {item.isoformat()}: {numbers}")

    if outside_range:
        print("First timestamps outside range:")
        for item in outside_range[:10]:
            print(f"  {item.isoformat()}")


report("actual_load", "quantity")
report("day_ahead_prices", "price.amount")