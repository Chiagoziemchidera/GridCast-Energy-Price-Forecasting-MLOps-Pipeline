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
switch_utc = datetime(2025, 10, 1, tzinfo=berlin).astimezone(timezone.utc)
end_utc = datetime(2026, 12, 11, tzinfo=berlin).astimezone(timezone.utc)

expected_hours = set()
hour = start_utc
while hour < end_utc:
    expected_hours.add(hour)
    hour += timedelta(hours=1)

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
            return child.text.strip()
    return None


def sequence_rank(sequence):
    # Keep the previous preference for sequence 1.
    # Use sequence 2 only when sequence 1 is absent.
    if sequence == "1":
        return 0
    if sequence == "2":
        return 1
    return 2


# Store readings by resolution, timestamp, then sequence.
interval_values = defaultdict(lambda: defaultdict(list))
periods_used = Counter()
raw_points_by_resolution = Counter()
expanded_intervals_by_resolution = Counter()
missing_month_files = []

for month in months:
    file_path = raw_folder / f"entsoe_day_ahead_prices_{month}.xml"

    if not file_path.exists():
        missing_month_files.append(month)
        continue

    root = ET.parse(file_path).getroot()

    for series in root.iter():
        if local_name(series.tag) != "TimeSeries":
            continue

        sequence = (
            find_text(
                series,
                "classificationSequence_AttributeInstanceComponent.position",
            )
            or "unknown"
        )

        for period in series.iter():
            if local_name(period.tag) != "Period":
                continue

            resolution = find_text(period, "resolution")
            start_text = find_text(period, "start")
            end_text = find_text(period, "end")

            if not resolution or not start_text or not end_text:
                continue

            period_start = datetime.fromisoformat(
                start_text.replace("Z", "+00:00")
            ).astimezone(timezone.utc)
            period_end = datetime.fromisoformat(
                end_text.replace("Z", "+00:00")
            ).astimezone(timezone.utc)

            # The market changed to 15-minute prices for delivery
            # beginning October 1, 2025.
            required_resolution = (
                "PT60M" if period_start < switch_utc else "PT15M"
            )
            if resolution != required_resolution:
                continue

            if resolution == "PT60M":
                interval = timedelta(hours=1)
            elif resolution == "PT15M":
                interval = timedelta(minutes=15)
            else:
                continue

            interval_count = int((period_end - period_start) / interval)
            points = []

            for point in period.iter():
                if local_name(point.tag) != "Point":
                    continue

                position_text = find_text(point, "position")
                price_text = find_text(point, "price.amount")

                if position_text and price_text:
                    points.append((int(position_text), float(price_text)))

            points.sort()
            raw_points_by_resolution[resolution] += len(points)
            periods_used[(resolution, sequence)] += 1

            # Expand A03 blocks: each price applies until the next point.
            for index, (position, price) in enumerate(points):
                next_position = (
                    points[index + 1][0]
                    if index + 1 < len(points)
                    else interval_count + 1
                )

                for current_position in range(position, next_position):
                    timestamp = period_start + interval * (current_position - 1)

                    if start_utc <= timestamp < end_utc:
                        interval_values[(resolution, timestamp)][sequence].append(
                            price
                        )
                        expanded_intervals_by_resolution[resolution] += 1


# Prefer sequence 1, then sequence 2. If the preferred sequence has
# conflicting values for a timestamp, leave that timestamp out for review.
clean_values = {}
selected_sequence_counts = Counter()
duplicate_occurrences = 0
conflicting_intervals = 0

for key, readings_by_sequence in interval_values.items():
    sequences = sorted(readings_by_sequence, key=sequence_rank)

    for sequence in sequences:
        values = readings_by_sequence[sequence]
        distinct_values = set(values)

        if len(values) > 1:
            duplicate_occurrences += len(values) - 1

        if len(distinct_values) > 1:
            conflicting_intervals += 1
            break

        clean_values[key] = values[0]
        selected_sequence_counts[sequence] += 1
        break


# Use hourly source values before the market change.
hourly_prices = {}
for (resolution, timestamp), price in clean_values.items():
    if resolution == "PT60M":
        hourly_prices[timestamp] = price

# After the market change, average four quarter-hour prices per UTC hour.
quarter_hour_values = defaultdict(list)
for (resolution, timestamp), price in clean_values.items():
    if resolution == "PT15M":
        hour_start = timestamp.replace(minute=0, second=0, microsecond=0)
        quarter_hour_values[hour_start].append(price)

incomplete_quarter_hours = 0
for hour_start, prices in quarter_hour_values.items():
    if len(prices) == 4:
        hourly_prices[hour_start] = sum(prices) / 4
    else:
        incomplete_quarter_hours += 1


missing_hours = expected_hours - set(hourly_prices)
extra_hours = set(hourly_prices) - expected_hours

output_file = (
    output_folder
    / "day_ahead_prices_hourly_2020-01-01_to_2026-12-10.csv"
)

with output_file.open("w", newline="", encoding="utf-8") as file:
    writer = csv.DictWriter(
        file,
        fieldnames=["timestamp_utc", "day_ahead_price_eur_mwh"],
    )
    writer.writeheader()

    for timestamp in sorted(expected_hours):
        writer.writerow({
            "timestamp_utc": timestamp.isoformat(),
            "day_ahead_price_eur_mwh": hourly_prices.get(timestamp, ""),
        })


print(f"Expected hourly timestamps: {len(expected_hours):,}")
print(f"Periods used by resolution and sequence: {dict(periods_used)}")
print(f"Selected intervals by sequence: {dict(selected_sequence_counts)}")
print(f"Raw points used by resolution: {dict(raw_points_by_resolution)}")
print(
    "Expanded intervals by resolution: "
    f"{dict(expanded_intervals_by_resolution)}"
)
print(f"Duplicate occurrences within a sequence: {duplicate_occurrences:,}")
print(f"Conflicting intervals within a sequence: {conflicting_intervals:,}")
print(f"Hours missing a price: {len(missing_hours):,}")
print(f"Hours outside the expected range: {len(extra_hours):,}")
print(f"Incomplete quarter-hour groups: {incomplete_quarter_hours:,}")
print(f"Months with missing XML files: {missing_month_files or 'none'}")
print(f"Hourly prices saved to: {output_file}")