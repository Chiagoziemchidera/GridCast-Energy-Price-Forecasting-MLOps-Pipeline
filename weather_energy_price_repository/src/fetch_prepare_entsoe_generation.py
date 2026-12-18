import csv
import os
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo


# Match the existing hourly dataset, including its final timestamp:
# 2026-11-19 00:00 Germany time.
germany_timezone = ZoneInfo("Europe/Berlin")
utc = timezone.utc
start_date = date(2020, 1, 1)
end_local = datetime(2026, 12, 11, 0, 0, tzinfo=germany_timezone)

germany_domain = "10Y1001A1001A83F"

project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
processed_folder = project_folder / "data" / "processed"
raw_folder.mkdir(parents=True, exist_ok=True)
processed_folder.mkdir(parents=True, exist_ok=True)

output_file = (
    processed_folder
    / "actual_generation_by_type_hourly_2020-01-01_to_2026-12-10.csv"
)

token = os.getenv("ENTSOE_API_TOKEN")
if not token:
    raise RuntimeError(
        "ENTSOE_API_TOKEN is not set in this PowerShell session."
    )

start_local = datetime.combine(
    start_date,
    datetime_time.min,
    tzinfo=germany_timezone,
)
start_utc = start_local.astimezone(utc)
end_utc = end_local.astimezone(utc)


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
    ).astimezone(utc)


def resolution_delta(value):
    resolutions = {
        "PT15M": timedelta(minutes=15),
        "PT30M": timedelta(minutes=30),
        "PT60M": timedelta(hours=1),
    }

    if value not in resolutions:
        raise ValueError(f"Unsupported resolution: {value}")

    return resolutions[value]


def next_month(first_day):
    if first_day.month == 12:
        return date(first_day.year + 1, 1, 1)

    return date(first_day.year, first_day.month + 1, 1)


def fetch_month(month_start, month_end_local, use_cache=True):
    month_text = month_start.strftime("%Y%m")
    xml_file = raw_folder / (
        f"entsoe_actual_generation_by_type_{month_text}.xml"
    )

    # Reuse saved XML for complete months.
    # The final partial month is fetched again to include the corrected cutoff.
    if use_cache and xml_file.exists():
        try:
            cached_root = ET.parse(xml_file).getroot()
            cached_series = [
                element for element in cached_root.iter()
                if local_name(element.tag) == "TimeSeries"
            ]

            if cached_series:
                return xml_file, cached_root
        except ET.ParseError:
            pass

    request_start_local = datetime.combine(
        month_start,
        datetime_time.min,
        tzinfo=germany_timezone,
    )

    request_start = request_start_local.astimezone(utc)
    request_end = month_end_local.astimezone(utc)

    parameters = {
        "securityToken": token,
        "documentType": "A75",
        "processType": "A16",
        "in_Domain": germany_domain,
        "periodStart": request_start.strftime("%Y%m%d%H%M"),
        "periodEnd": request_end.strftime("%Y%m%d%H%M"),
    }

    url = (
        "https://web-api.tp.entsoe.eu/api?"
        + urlencode(parameters)
    )

    for attempt in range(5):
        try:
            with urlopen(url, timeout=120) as response:
                xml_data = response.read()

            root = ET.fromstring(xml_data)
            series = [
                element for element in root.iter()
                if local_name(element.tag) == "TimeSeries"
            ]

            if not series:
                xml_file.write_bytes(xml_data)
                raise RuntimeError(
                    f"ENTSO-E returned no time series for {month_text}. "
                    f"Response saved to: {xml_file}"
                )

            xml_file.write_bytes(xml_data)
            return xml_file, root

        except HTTPError as error:
            response_text = error.read().decode(
                "utf-8",
                errors="replace",
            )[:800]

            if error.code in (429, 500, 502, 503, 504) and attempt < 4:
                wait_seconds = 2 ** (attempt + 1)
                print(
                    f"HTTP {error.code} for {month_text}; "
                    f"retrying in {wait_seconds} seconds..."
                )
                time.sleep(wait_seconds)
                continue

            raise RuntimeError(
                f"ENTSO-E HTTP error {error.code} for {month_text}: "
                f"{response_text}"
            ) from None

        except (URLError, TimeoutError, ConnectionResetError) as error:
            if attempt == 4:
                raise RuntimeError(
                    f"Could not fetch {month_text} after five attempts: "
                    f"{error}"
                ) from None

            wait_seconds = 2 ** (attempt + 1)
            print(
                f"Connection issue for {month_text}; "
                f"retrying in {wait_seconds} seconds..."
            )
            time.sleep(wait_seconds)

    raise RuntimeError(f"Failed to fetch {month_text}.")


# Store values by production type and quarter-hour timestamp.
values_by_type = defaultdict(lambda: defaultdict(list))
series_by_type = defaultdict(int)
quarter_points_by_type = defaultdict(int)

months_processed = 0
series_skipped = 0
conflicts = []

month = start_date

while datetime.combine(
    month,
    datetime_time.min,
    tzinfo=germany_timezone,
) < end_local:
    following_month = next_month(month)

    calendar_month_end = datetime.combine(
        following_month,
        datetime_time.min,
        tzinfo=germany_timezone,
    )

    effective_month_end = min(calendar_month_end, end_local)
    is_full_month = effective_month_end == calendar_month_end

    print(f"Fetching or reading generation data for {month:%Y-%m}...")

    xml_file, root = fetch_month(
        month_start=month,
        month_end_local=effective_month_end,
        use_cache=(is_full_month and month.strftime("%Y%m") < "202611"),
    )
    months_processed += 1

    series_list = [
        element for element in root.iter()
        if local_name(element.tag) == "TimeSeries"
    ]

    for series in series_list:
        production_type = find_text(series, "psrType")

        in_domain = (
            find_text(series, "inBiddingZone_Domain.mRID")
            or find_text(series, "in_Domain.mRID")
        )

        # Keep generation for Germany. Exclude the opposite-domain series.
        if not production_type or in_domain != germany_domain:
            series_skipped += 1
            continue

        series_by_type[production_type] += 1

        for period in series.iter():
            if local_name(period.tag) != "Period":
                continue

            period_start_text = find_text(period, "start")
            resolution = find_text(period, "resolution")

            if not period_start_text or not resolution:
                continue

            period_start = parse_utc(period_start_text)
            interval = resolution_delta(resolution)
            quarter_count = int(interval.total_seconds() // 900)

            for point in period.iter():
                if local_name(point.tag) != "Point":
                    continue

                position = find_text(point, "position")
                quantity = find_text(point, "quantity")

                if not position or not quantity:
                    continue

                interval_start = period_start + interval * (
                    int(position) - 1
                )
                value = float(quantity)

                # Expand 30-minute or hourly values into quarter-hour slots.
                for quarter in range(quarter_count):
                    quarter_time = interval_start + timedelta(
                        minutes=15 * quarter
                    )

                    if start_utc <= quarter_time < end_utc:
                        values_by_type[production_type][quarter_time].append(
                            value
                        )
                        quarter_points_by_type[production_type] += 1

    month = following_month
    time.sleep(0.3)


# Keep identical duplicate readings once. Leave conflicting timestamps out.
clean_values = defaultdict(dict)

for production_type, readings in values_by_type.items():
    for point_time, values in readings.items():
        first_value = values[0]

        if all(abs(value - first_value) < 0.000001 for value in values):
            clean_values[production_type][point_time] = first_value
        else:
            conflicts.append(
                (production_type, point_time, sorted(set(values)))
            )


# Build the full expected hourly timestamp range.
expected_hours = []
hour = start_utc

while hour < end_utc:
    expected_hours.append(hour)
    hour += timedelta(hours=1)


# Create hourly averages only when all four quarter-hour readings exist.
production_types = sorted(values_by_type)
hourly_rows = []

for hour in expected_hours:
    row = {"timestamp_utc": hour.isoformat()}

    for production_type in production_types:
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
    for production_type in production_types
]

with output_file.open("w", newline="", encoding="utf-8") as file:
    writer = csv.DictWriter(file, fieldnames=columns)
    writer.writeheader()
    writer.writerows(hourly_rows)


print("\nGeneration history preparation finished.")
print(f"Months processed: {months_processed}")
print(f"Series skipped because they were not German generation: {series_skipped}")
print(f"Production types found: {len(production_types)}")
print(f"Expected hourly rows: {len(expected_hours):,}")

if expected_hours:
    print(f"First timestamp: {expected_hours[0].isoformat()}")
    print(f"Last timestamp:  {expected_hours[-1].isoformat()}")

print(f"Conflicting type/timestamp readings: {len(conflicts)}")

for production_type in production_types:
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
        f"quarter_points={len(clean_values[production_type]):,}, "
        f"complete_hours={complete_hours:,}/{len(expected_hours):,}"
    )

for production_type, point_time, values in conflicts[:10]:
    print(
        f"Conflict: {production_type} at "
        f"{point_time.isoformat()}: {values}"
    )

print(f"Hourly generation CSV saved to: {output_file}")