import csv
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo


project_folder = Path(__file__).resolve().parent.parent

xml_file = (
    project_folder
    / "data"
    / "raw"
    / "entsoe_actual_generation_by_type_2025-01-01_to_2025-01-07.xml"
)

output_folder = project_folder / "data" / "processed"
output_folder.mkdir(parents=True, exist_ok=True)

output_file = (
    output_folder
    / "actual_generation_by_type_hourly_2025-01-01_to_2025-01-07.csv"
)

germany_domain = "10Y1001A1001A83F"

# The pilot covers seven full days in Germany local time.
berlin = ZoneInfo("Europe/Berlin")
start_utc = datetime(
    2025, 1, 1, 0, 0, tzinfo=berlin
).astimezone(timezone.utc)
end_utc = datetime(
    2025, 1, 8, 0, 0, tzinfo=berlin
).astimezone(timezone.utc)

expected_quarters = []
timestamp = start_utc
while timestamp < end_utc:
    expected_quarters.append(timestamp)
    timestamp += timedelta(minutes=15)

expected_hours = []
timestamp = start_utc
while timestamp < end_utc:
    expected_hours.append(timestamp)
    timestamp += timedelta(hours=1)


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    if element is None:
        return None

    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text.strip()

    return None


def parse_utc(value):
    return datetime.fromisoformat(
        value.replace("Z", "+00:00")
    ).astimezone(timezone.utc)


def resolution_delta(value):
    resolutions = {
        "PT15M": timedelta(minutes=15),
        "PT30M": timedelta(minutes=30),
        "PT60M": timedelta(hours=1),
    }

    if value not in resolutions:
        raise ValueError(f"Unsupported resolution: {value}")

    return resolutions[value]


if not xml_file.exists():
    raise FileNotFoundError(f"Could not find the XML file: {xml_file}")

root = ET.parse(xml_file).getroot()

time_series = [
    element for element in root.iter()
    if local_name(element.tag) == "TimeSeries"
]

# Store all readings by production type and timestamp.
values_by_type = defaultdict(lambda: defaultdict(list))
raw_points_by_type = defaultdict(int)
series_by_type = defaultdict(int)

skipped_series = 0
selected_series = 0

for series_number, series in enumerate(time_series, start=1):
    production_type = find_text(series, "psrType")

    # ENTSO-E XML domain tags include the ".mRID" suffix.
    in_domain = (
        find_text(series, "inBiddingZone_Domain.mRID")
        or find_text(series, "in_Domain.mRID")
    )
    out_domain = (
        find_text(series, "outBiddingZone_Domain.mRID")
        or find_text(series, "out_Domain.mRID")
    )

    # Keep generation entering the German domain. Skip any series
    # that only identifies Germany as its out-domain.
    if not production_type or in_domain != germany_domain:
        skipped_series += 1
        print(
            f"Skipping series {series_number}: "
            f"type={production_type}, "
            f"in_domain={in_domain}, "
            f"out_domain={out_domain}"
        )
        continue

    selected_series += 1
    series_by_type[production_type] += 1

    periods = [
        element for element in series.iter()
        if local_name(element.tag) == "Period"
    ]

    for period in periods:
        period_start_text = find_text(period, "start")
        resolution = find_text(period, "resolution")

        if not period_start_text or not resolution:
            print(
                f"Skipping a period in series {series_number}: "
                "period start or resolution is missing."
            )
            continue

        period_start = parse_utc(period_start_text)
        step = resolution_delta(resolution)

        for point in period.iter():
            if local_name(point.tag) != "Point":
                continue

            position = find_text(point, "position")
            quantity = find_text(point, "quantity")

            if not position or not quantity:
                continue

            point_time = period_start + step * (int(position) - 1)

            if start_utc <= point_time < end_utc:
                values_by_type[production_type][point_time].append(
                    float(quantity)
                )
                raw_points_by_type[production_type] += 1


if not values_by_type:
    raise RuntimeError(
        "No generation series matched the German domain. "
        "Check the domain values printed for the skipped series."
    )

# Keep identical duplicate readings once. Exclude conflicting timestamps
# from hourly averages so the script does not choose one value arbitrarily.
clean_values = defaultdict(dict)
conflicts = []

for production_type, readings in values_by_type.items():
    for point_time, values in readings.items():
        first_value = values[0]

        if all(abs(value - first_value) < 0.000001 for value in values):
            clean_values[production_type][point_time] = first_value
        else:
            conflicts.append(
                (production_type, point_time, sorted(set(values)))
            )

# Create one row per hour. A type receives an hourly value only when all
# four quarter-hour values are present and unconflicted.
hourly_rows = []

for hour in expected_hours:
    row = {"timestamp_utc": hour.isoformat()}

    for production_type in sorted(values_by_type):
        quarter_values = [
            clean_values[production_type].get(
                hour + timedelta(minutes=15 * quarter)
            )
            for quarter in range(4)
        ]

        if all(value is not None for value in quarter_values):
            row[f"{production_type}_mw"] = sum(quarter_values) / 4
        else:
            row[f"{production_type}_mw"] = ""

    hourly_rows.append(row)

columns = ["timestamp_utc"] + [
    f"{production_type}_mw"
    for production_type in sorted(values_by_type)
]

with output_file.open("w", newline="", encoding="utf-8") as file:
    writer = csv.DictWriter(file, fieldnames=columns)
    writer.writeheader()
    writer.writerows(hourly_rows)

print(f"\nXML time series returned: {len(time_series)}")
print(f"Generation series selected: {selected_series}")
print(f"Other or unmatched series skipped: {skipped_series}")
print(f"Expected quarter-hour timestamps: {len(expected_quarters):,}")
print(f"Expected hourly rows: {len(expected_hours):,}")
print(f"Production types included: {len(values_by_type)}")

for production_type in sorted(values_by_type):
    unique_quarters = len(clean_values[production_type])
    missing_quarters = len(expected_quarters) - unique_quarters

    complete_hours = sum(
        all(
            hour + timedelta(minutes=15 * quarter)
            in clean_values[production_type]
            for quarter in range(4)
        )
        for hour in expected_hours
    )

    print(
        f"{production_type}: "
        f"series={series_by_type[production_type]}, "
        f"raw_points={raw_points_by_type[production_type]:,}, "
        f"unique_quarters={unique_quarters:,}, "
        f"missing_quarters={missing_quarters:,}, "
        f"complete_hours={complete_hours:,}/{len(expected_hours):,}"
    )

print(f"Conflicting type/timestamp readings: {len(conflicts)}")

for production_type, point_time, values in conflicts[:10]:
    print(
        f"  {production_type} at {point_time.isoformat()}: {values}"
    )

print(f"Hourly pilot CSV saved to: {output_file}")