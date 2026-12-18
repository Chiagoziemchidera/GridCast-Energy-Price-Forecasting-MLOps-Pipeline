import csv
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
output_folder = project_folder / "data" / "processed"
output_folder.mkdir(parents=True, exist_ok=True)

berlin = ZoneInfo("Europe/Berlin")
start_utc = datetime(2020, 1, 1, tzinfo=berlin).astimezone(timezone.utc)
end_utc = datetime(2026, 12, 11, tzinfo=berlin).astimezone(timezone.utc)

expected_quarters = set()
timestamp = start_utc
while timestamp < end_utc:
    expected_quarters.add(timestamp)
    timestamp += timedelta(minutes=15)

expected_hours = set()
timestamp = start_utc
while timestamp < end_utc:
    expected_hours.add(timestamp)
    timestamp += timedelta(hours=1)

months = [
    f"{year}{month:02d}"
    for year in range(2020, 2026)
    for month in range(1, 13)
] + [
    f"2026{month:02d}"
    for month in range(1, 13)
]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


quarter_values = defaultdict(list)
raw_points_by_resolution = Counter()
expanded_intervals_by_resolution = Counter()
unit_counts = Counter()
missing_month_files = []

for month in months:
    file_path = raw_folder / f"entsoe_actual_load_{month}.xml"

    if not file_path.exists():
        missing_month_files.append(month)
        continue

    root = ET.parse(file_path).getroot()

    for series in root.iter():
        if local_name(series.tag) != "TimeSeries":
            continue

        unit = find_text(series, "quantity_Measure_Unit.name") or "unknown"
        unit_counts[unit] += 1

        for period in series.iter():
            if local_name(period.tag) != "Period":
                continue

            resolution = find_text(period, "resolution")
            if resolution != "PT15M":
                continue

            period_start = datetime.fromisoformat(
                find_text(period, "start").replace("Z", "+00:00")
            )
            period_end = datetime.fromisoformat(
                find_text(period, "end").replace("Z", "+00:00")
            )
            interval = timedelta(minutes=15)
            interval_count = int((period_end - period_start) / interval)

            points = []
            for point in period.iter():
                if local_name(point.tag) != "Point":
                    continue

                position = int(find_text(point, "position"))
                value = float(find_text(point, "quantity"))
                points.append((position, value))

            points.sort()
            raw_points_by_resolution[resolution] += len(points)

            # Expand A03 blocks: each value applies until the next point.
            for index, (position, value) in enumerate(points):
                if index + 1 < len(points):
                    next_position = points[index + 1][0]
                else:
                    next_position = interval_count + 1

                for current_position in range(position, next_position):
                    interval_time = period_start + interval * (
                        current_position - 1
                    )

                    if start_utc <= interval_time < end_utc:
                        quarter_values[interval_time].append(value)
                        expanded_intervals_by_resolution[resolution] += 1


duplicate_occurrences = 0
conflicting_intervals = 0
load_by_quarter = {}

for timestamp, values in quarter_values.items():
    if len(values) > 1:
        duplicate_occurrences += len(values) - 1

    if len(set(values)) > 1:
        conflicting_intervals += 1
        continue

    load_by_quarter[timestamp] = values[0]


load_by_hour = defaultdict(list)
for timestamp, value in load_by_quarter.items():
    hour_start = timestamp.replace(minute=0, second=0, microsecond=0)
    load_by_hour[hour_start].append(value)

hourly_load = {}
for hour_start, values in load_by_hour.items():
    if len(values) == 4:
        hourly_load[hour_start] = sum(values) / 4


missing_quarters = expected_quarters - set(load_by_quarter)
missing_hours = expected_hours - set(hourly_load)
extra_hours = set(hourly_load) - expected_hours
incomplete_hours = sum(
    1 for values in load_by_hour.values()
    if len(values) != 4
)

output_file = (
    output_folder
    / "actual_load_hourly_2020-01-01_to_2026-12-10.csv"
)

with output_file.open("w", newline="", encoding="utf-8") as file:
    writer = csv.DictWriter(
        file,
        fieldnames=["timestamp_utc", "actual_load_mw"],
    )
    writer.writeheader()

    for timestamp in sorted(expected_hours):
        value = hourly_load.get(timestamp)
        writer.writerow({
            "timestamp_utc": timestamp.isoformat(),
            "actual_load_mw": value if value is not None else "",
        })

print(f"Expected quarter-hour intervals: {len(expected_quarters):,}")
print(f"Expanded quarter-hour intervals: {len(load_by_quarter):,}")
print(f"Missing quarter-hour intervals: {len(missing_quarters):,}")
print(f"Raw points by resolution: {dict(raw_points_by_resolution)}")
print(
    "Expanded intervals by resolution: "
    f"{dict(expanded_intervals_by_resolution)}"
)
print(f"Quantity units in XML: {dict(unit_counts)}")
print(f"Duplicate occurrences: {duplicate_occurrences:,}")
print(f"Intervals with conflicting load values: {conflicting_intervals:,}")
print(f"Expected hourly records: {len(expected_hours):,}")
print(f"Hours missing a complete load value: {len(missing_hours):,}")
print(f"Hours outside the expected range: {len(extra_hours):,}")
print(f"Hours with fewer or more than four quarter-hour values: {incomplete_hours:,}")
print(f"Months with missing XML files: {missing_month_files or 'none'}")
print(f"Hourly actual load saved to: {output_file}")