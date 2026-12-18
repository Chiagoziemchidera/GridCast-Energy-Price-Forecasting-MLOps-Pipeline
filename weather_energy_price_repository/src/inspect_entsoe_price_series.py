import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path


project_folder = Path(__file__).resolve().parent.parent
file_path = (
    project_folder
    / "data"
    / "raw"
    / "entsoe_day_ahead_prices_202510.xml"
)

target_period_start = "2025-09-30T22:00Z"


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def print_leaf_fields(element, prefix=""):
    for child in element:
        name = local_name(child.tag)

        if name == "Period":
            continue

        path = f"{prefix}.{name}" if prefix else name

        if len(child) == 0:
            print(f"  {path}: {child.text}")
        else:
            print_leaf_fields(child, path)


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


root = ET.parse(file_path).getroot()

print("Document metadata:")
for child in root:
    if local_name(child.tag) != "TimeSeries":
        print_leaf_fields(child)

for series_number, series in enumerate(
    (
        element for element in root.iter()
        if local_name(element.tag) == "TimeSeries"
    ),
    start=1,
):
    matching_periods = [
        period
        for period in series.iter()
        if local_name(period.tag) == "Period"
        and find_text(period, "start") == target_period_start
    ]

    for period in matching_periods:
        print(f"\nSeries {series_number} metadata:")
        print_leaf_fields(series)

        resolution = find_text(period, "resolution")
        start_text = find_text(period, "start")
        end_text = find_text(period, "end")

        start_time = datetime.fromisoformat(
            start_text.replace("Z", "+00:00")
        )
        end_time = datetime.fromisoformat(
            end_text.replace("Z", "+00:00")
        )

        if resolution == "PT15M":
            interval = timedelta(minutes=15)
        elif resolution == "PT60M":
            interval = timedelta(hours=1)
        else:
            print(f"Unsupported resolution: {resolution}")
            continue

        total_positions = int((end_time - start_time) / interval)

        points = []
        for point in period.iter():
            if local_name(point.tag) != "Point":
                continue

            position = int(find_text(point, "position"))
            price = float(find_text(point, "price.amount"))
            points.append((position, price))

        points.sort()

        print(f"Period start: {start_text}")
        print(f"Period end: {end_text}")
        print(f"Resolution: {resolution}")
        print(f"Raw price points: {len(points)}")
        print("Expanded first eight intervals:")

        for index, (position, price) in enumerate(points):
            next_position = (
                points[index + 1][0]
                if index + 1 < len(points)
                else total_positions + 1
            )

            for current_position in range(position, next_position):
                if current_position > 8:
                    break

                interval_time = start_time + interval * (current_position - 1)
                print(
                    f"  position {current_position}, "
                    f"{interval_time.isoformat()}, "
                    f"{price} EUR/MWh"
                )

            if position > 8:
                break