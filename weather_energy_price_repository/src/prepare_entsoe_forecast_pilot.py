import csv
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path


# This script is in src/, so the project folder is its parent directory.
project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
processed_folder = project_folder / "data" / "processed"
processed_folder.mkdir(parents=True, exist_ok=True)

delivery_date = "2025-01-01"
interval_minutes = 15
expected_intervals = 24 * 60 // interval_minutes

input_files = {
    "load": raw_folder
    / f"entsoe_day_ahead_load_forecast_{delivery_date}.xml",
    "wind_solar": raw_folder
    / f"entsoe_day_ahead_wind_solar_forecast_{delivery_date}.xml",
    "aggregated_generation": raw_folder
    / f"entsoe_day_ahead_aggregated_generation_forecast_{delivery_date}.xml",
}

output_file = (
    processed_folder
    / f"day_ahead_forecasts_{delivery_date}.csv"
)

output_columns = [
    "timestamp_utc",
    "day_ahead_load_forecast_mw",
    "day_ahead_total_generation_forecast_mw",
    "solar_generation_forecast_mw",
    "wind_offshore_forecast_mw",
    "wind_onshore_forecast_mw",
]


def local_name(tag):
    """Return an XML tag without its namespace."""
    return tag.rsplit("}", 1)[-1]


def child_text(element, wanted_name):
    """Find the first matching descendant tag and return its text."""
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text.strip()
    return None


def parse_timestamp(value):
    """Parse an ISO timestamp from ENTSO-E XML as a UTC datetime."""
    if not value:
        raise ValueError("An XML timestamp was missing.")

    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def read_document(path):
    if not path.exists():
        raise FileNotFoundError(f"Could not find input XML: {path}")

    return ET.parse(path).getroot()


def expand_period(period):
    """
    Convert a Period's Point elements to timestamp/value pairs.

    For curveType A03, each point's value applies from that point's
    position until the next point's position. This expands those blocks
    into the underlying 15-minute intervals.
    """
    time_interval = None
    for child in period:
        if local_name(child.tag) == "timeInterval":
            time_interval = child
            break

    if time_interval is None:
        raise ValueError("A Period was missing its timeInterval.")

    period_start = parse_timestamp(child_text(time_interval, "start"))
    period_end = parse_timestamp(child_text(time_interval, "end"))
    resolution_text = child_text(period, "resolution")

    if not resolution_text or not resolution_text.startswith("PT"):
        raise ValueError(f"Unsupported period resolution: {resolution_text}")

    resolution_minutes = int(resolution_text[2:].removesuffix("M"))
    step = timedelta(minutes=resolution_minutes)

    if resolution_minutes != interval_minutes:
        raise ValueError(
            f"Expected PT{interval_minutes}M data, "
            f"but found {resolution_text}."
        )

    raw_points = []
    for point in period:
        if local_name(point.tag) != "Point":
            continue

        position_text = child_text(point, "position")
        quantity_text = child_text(point, "quantity")

        if not position_text or not quantity_text:
            continue

        position = int(position_text)
        value = float(quantity_text)
        raw_points.append((position, value))

    raw_points.sort(key=lambda item: item[0])

    expanded = {}
    for index, (position, value) in enumerate(raw_points):
        block_start = period_start + (position - 1) * step

        if index + 1 < len(raw_points):
            next_position = raw_points[index + 1][0]
            block_end = period_start + (next_position - 1) * step
        else:
            block_end = period_end

        timestamp = block_start
        while timestamp < block_end and timestamp < period_end:
            existing = expanded.get(timestamp)
            if existing is not None and existing != value:
                raise ValueError(
                    "Conflicting values within one period at "
                    f"{timestamp.isoformat()}: {existing} and {value}"
                )
            expanded[timestamp] = value
            timestamp += step

    return expanded, resolution_text, len(raw_points), period_start, period_end


def extract_forecast(path, series_matcher, label):
    """
    Find matching XML time series and return their expanded intervals.

    series_matcher receives a dictionary of metadata from each TimeSeries.
    """
    root = read_document(path)
    document_created = child_text(root, "createdDateTime")
    document_type = local_name(root.tag)

    values_by_timestamp = {}
    matched_series = 0
    raw_point_count = 0
    resolutions = set()
    period_bounds = []

    for series in root.iter():
        if local_name(series.tag) != "TimeSeries":
            continue

        metadata = {
            "business_type": child_text(series, "businessType"),
            "psr_type": child_text(series, "psrType"),
            "curve_type": child_text(series, "curveType"),
        }

        if not series_matcher(metadata):
            continue

        matched_series += 1

        for period in series:
            if local_name(period.tag) != "Period":
                continue

            expanded, resolution, point_count, start, end = expand_period(period)
            raw_point_count += point_count
            resolutions.add(resolution)
            period_bounds.append((start, end))

            for timestamp, value in expanded.items():
                existing = values_by_timestamp.get(timestamp)
                if existing is not None and existing != value:
                    raise ValueError(
                        f"{label} has conflicting series values at "
                        f"{timestamp.isoformat()}: {existing} and {value}"
                    )
                values_by_timestamp[timestamp] = value

    if matched_series == 0:
        raise ValueError(
            f"No matching {label} series found in {path.name}."
        )

    return {
        "values": values_by_timestamp,
        "series_count": matched_series,
        "raw_point_count": raw_point_count,
        "resolutions": sorted(resolutions),
        "period_bounds": period_bounds,
        "document_created": document_created,
        "document_type": document_type,
    }


print("Reading ENTSO-E forecast XML files...")

forecasts = {
    "day_ahead_load_forecast_mw": extract_forecast(
        input_files["load"],
        lambda m: m["business_type"] == "A04",
        "day-ahead load forecast",
    ),
    "day_ahead_total_generation_forecast_mw": extract_forecast(
        input_files["aggregated_generation"],
        lambda m: m["business_type"] == "A01",
        "aggregated generation forecast",
    ),
    "solar_generation_forecast_mw": extract_forecast(
        input_files["wind_solar"],
        lambda m: m["psr_type"] == "B16",
        "solar forecast",
    ),
    "wind_offshore_forecast_mw": extract_forecast(
        input_files["wind_solar"],
        lambda m: m["psr_type"] == "B18",
        "offshore wind forecast",
    ),
    "wind_onshore_forecast_mw": extract_forecast(
        input_files["wind_solar"],
        lambda m: m["psr_type"] == "B19",
        "onshore wind forecast",
    ),
}

# Use the load forecast's delivery period to build the expected 96 timestamps.
load_periods = forecasts["day_ahead_load_forecast_mw"]["period_bounds"]
delivery_start = min(start for start, _ in load_periods)
delivery_end = max(end for _, end in load_periods)
step = timedelta(minutes=interval_minutes)

expected_timestamps = []
timestamp = delivery_start
while timestamp < delivery_end:
    expected_timestamps.append(timestamp)
    timestamp += step

if len(expected_timestamps) != expected_intervals:
    raise ValueError(
        f"Expected {expected_intervals} intervals for one day, "
        f"but the load forecast period contains {len(expected_timestamps)}."
    )

with output_file.open("w", newline="", encoding="utf-8") as file:
    writer = csv.DictWriter(file, fieldnames=output_columns)
    writer.writeheader()

    for timestamp in expected_timestamps:
        row = {
            "timestamp_utc": timestamp.isoformat(),
        }

        for column in output_columns[1:]:
            value = forecasts[column]["values"].get(timestamp)
            row[column] = "" if value is None else value

        writer.writerow(row)

print("\nForecast files parsed:")
for column, forecast in forecasts.items():
    available = sum(
        timestamp in forecast["values"]
        for timestamp in expected_timestamps
    )
    print(
        f"  {column}: series={forecast['series_count']}, "
        f"raw_points={forecast['raw_point_count']}, "
        f"intervals_present={available}/{len(expected_timestamps)}, "
        f"resolution={forecast['resolutions']}, "
        f"document_created={forecast['document_created']}"
    )

print(f"\nExpected intervals: {len(expected_timestamps)}")
print(f"Forecast CSV saved to: {output_file}")