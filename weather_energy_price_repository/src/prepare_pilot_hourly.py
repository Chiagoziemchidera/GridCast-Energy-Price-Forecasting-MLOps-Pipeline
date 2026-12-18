import csv
import json
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
output_folder = project_folder / "data" / "processed"
output_folder.mkdir(parents=True, exist_ok=True)

weather_file = (
    raw_folder
    / "historical_weather_berlin_2025-01-01_to_2025-01-07.json"
)
load_file = (
    raw_folder
    / "entsoe_actual_load_2025-01-01_to_2025-01-07.xml"
)
price_file = (
    raw_folder
    / "entsoe_day_ahead_prices_2025-01-01_to_2025-01-07.xml"
)


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


def read_quarter_hour_values(file_path, value_tag):
    """Read only 15-minute ENTSO-E values and assign each a UTC timestamp."""
    root = ET.parse(file_path).getroot()
    values = []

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

            timestamp = period_start + timedelta(minutes=15 * (position - 1))
            values.append((timestamp, float(value_text)))

    return values


def average_four_intervals(quarter_hour_values):
    """Average four 15-minute values into one hourly value."""
    grouped = defaultdict(list)

    for timestamp, value in quarter_hour_values:
        hour = timestamp.replace(minute=0, second=0, microsecond=0)
        grouped[hour].append(value)

    hourly_values = {}
    for hour, values in grouped.items():
        hourly_values[hour] = sum(values) / 4 if len(values) == 4 else None

    return hourly_values


with weather_file.open("r", encoding="utf-8") as file:
    weather_data = json.load(file)

berlin_timezone = ZoneInfo(weather_data["timezone"])
weather_hourly = weather_data["hourly"]
weather_by_utc_hour = {}

for index, local_time_text in enumerate(weather_hourly["time"]):
    local_time = datetime.fromisoformat(local_time_text)

    if local_time.tzinfo is None:
        local_time = local_time.replace(tzinfo=berlin_timezone)

    utc_time = local_time.astimezone(timezone.utc)

    weather_by_utc_hour[utc_time] = {
        "temperature_2m_c": weather_hourly["temperature_2m"][index],
        "relative_humidity_2m_pct": weather_hourly[
            "relative_humidity_2m"
        ][index],
        "precipitation_mm": weather_hourly["precipitation"][index],
        "wind_speed_10m_kmh": weather_hourly["wind_speed_10m"][index],
        "cloud_cover_pct": weather_hourly["cloud_cover"][index],
    }


load_quarters = read_quarter_hour_values(load_file, "quantity")
price_quarters = read_quarter_hour_values(price_file, "price.amount")

load_by_utc_hour = average_four_intervals(load_quarters)
price_by_utc_hour = average_four_intervals(price_quarters)

output_file = (
    output_folder
    / "aligned_weather_energy_2025-01-01_to_2025-01-07.csv"
)

columns = [
    "timestamp_utc",
    "timestamp_berlin",
    "temperature_2m_c",
    "relative_humidity_2m_pct",
    "precipitation_mm",
    "wind_speed_10m_kmh",
    "cloud_cover_pct",
    "actual_load_mw",
    "day_ahead_price_eur_mwh",
]

missing_load = 0
missing_price = 0

with output_file.open("w", newline="", encoding="utf-8") as file:
    writer = csv.DictWriter(file, fieldnames=columns)
    writer.writeheader()

    for utc_time in sorted(weather_by_utc_hour):
        load_value = load_by_utc_hour.get(utc_time)
        price_value = price_by_utc_hour.get(utc_time)

        if load_value is None:
            missing_load += 1
        if price_value is None:
            missing_price += 1

        berlin_time = utc_time.astimezone(berlin_timezone)
        weather_values = weather_by_utc_hour[utc_time]

        writer.writerow({
            "timestamp_utc": utc_time.isoformat(),
            "timestamp_berlin": berlin_time.isoformat(),
            **weather_values,
            "actual_load_mw": load_value,
            "day_ahead_price_eur_mwh": price_value,
        })

print(f"Weather hourly records: {len(weather_by_utc_hour)}")
print(f"Actual-load 15-minute records: {len(load_quarters)}")
print(f"Day-ahead-price 15-minute records: {len(price_quarters)}")
print(f"Hours missing actual load: {missing_load}")
print(f"Hours missing price: {missing_price}")
print(f"Aligned pilot CSV saved to: {output_file}")