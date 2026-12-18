import csv
import getpass
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


project = Path(__file__).resolve().parent.parent
raw_folder = project / "data" / "raw"
processed_folder = project / "data" / "processed"

delivery_date = "2026-11-21"
berlin = ZoneInfo("Europe/Berlin")
utc = timezone.utc

token = os.getenv("ENTSOE_API_TOKEN")
if not token:
    token = getpass.getpass("ENTSO-E token: ")

local_start = datetime(2026, 11, 21, 0, 0, tzinfo=berlin)
local_end = local_start + timedelta(days=1)
utc_start = local_start.astimezone(utc)
utc_end = local_end.astimezone(utc)

parameters = {
    "securityToken": token,
    "documentType": "A44",
    "in_Domain": "10Y1001A1001A82H",
    "out_Domain": "10Y1001A1001A82H",
    "periodStart": utc_start.strftime("%Y%m%d%H%M"),
    "periodEnd": utc_end.strftime("%Y%m%d%H%M"),
}

request = Request(
    "https://web-api.tp.entsoe.eu/api?" + urlencode(parameters),
    headers={"User-Agent": "weather-energy-forecasting"},
)

xml_data = None
delays = [5, 15, 30]

for attempt in range(4):
    try:
        with urlopen(request, timeout=120) as response:
            xml_data = response.read()
        break
    except HTTPError as error:
        retryable = {408, 429, 500, 502, 503, 504, 599}
        if error.code not in retryable or attempt == 3:
            raise RuntimeError(
                f"ENTSO-E returned HTTP {error.code}; price file was not changed."
            ) from None
        print(f"Temporary HTTP {error.code}; retrying in {delays[attempt]} seconds.")
        time.sleep(delays[attempt])
    except (URLError, TimeoutError, ConnectionError) as error:
        if attempt == 3:
            raise RuntimeError(
                f"ENTSO-E request failed; price file was not changed: {error}"
            ) from None
        print(f"Connection issue; retrying in {delays[attempt]} seconds.")
        time.sleep(delays[attempt])

if xml_data is None:
    raise RuntimeError("No ENTSO-E response was received.")

root = ET.fromstring(xml_data)


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted):
    for child in element.iter():
        if local_name(child.tag) == wanted and child.text:
            return child.text.strip()
    return None


quarter_prices = {}

for series in root.iter():
    if local_name(series.tag) != "TimeSeries":
        continue

    sequence = find_text(
        series,
        "classificationSequence_AttributeInstanceComponent.position",
    )
    if sequence != "1":
        continue

    for period in series.iter():
        if local_name(period.tag) != "Period":
            continue

        start_text = find_text(period, "start")
        end_text = find_text(period, "end")
        resolution = find_text(period, "resolution")

        if not start_text or not end_text or resolution != "PT15M":
            continue

        period_start = datetime.fromisoformat(
            start_text.replace("Z", "+00:00")
        ).astimezone(utc)
        period_end = datetime.fromisoformat(
            end_text.replace("Z", "+00:00")
        ).astimezone(utc)
        interval = timedelta(minutes=15)
        interval_count = int((period_end - period_start) / interval)

        points = []
        for point in period.iter():
            if local_name(point.tag) != "Point":
                continue
            position = find_text(point, "position")
            price = find_text(point, "price.amount")
            if position and price:
                points.append((int(position), float(price)))

        points.sort()

        for index, (position, price) in enumerate(points):
            next_position = (
                points[index + 1][0]
                if index + 1 < len(points)
                else interval_count + 1
            )

            for current_position in range(position, next_position):
                timestamp = period_start + interval * (current_position - 1)
                if utc_start <= timestamp < utc_end:
                    quarter_prices.setdefault(timestamp, []).append(price)

expected_quarters = {
    utc_start + timedelta(minutes=15 * index)
    for index in range(96)
}

clean_prices = {}
for timestamp, values in quarter_prices.items():
    if len(set(values)) == 1:
        clean_prices[timestamp] = values[0]

missing_quarters = expected_quarters - set(clean_prices)
if missing_quarters:
    raise RuntimeError(
        f"ENTSO-E did not return all 96 quarter-hour prices. "
        f"{len(missing_quarters)} are still missing. The CSV was not changed."
    )

price_by_hour = {}
for hour_index in range(24):
    hour = utc_start + timedelta(hours=hour_index)
    quarters = [
        clean_prices[hour + timedelta(minutes=15 * i)]
        for i in range(4)
    ]
    price_by_hour[hour] = sum(quarters) / 4

price_file = (
    processed_folder
    / "day_ahead_prices_hourly_2020-01-01_to_2026-12-10.csv"
)

if not price_file.exists():
    raise FileNotFoundError(f"Price CSV not found: {price_file}")

with price_file.open("r", encoding="utf-8-sig", newline="") as file:
    reader = csv.DictReader(file)
    fieldnames = reader.fieldnames
    rows = list(reader)

if not fieldnames or "timestamp_utc" not in fieldnames:
    raise ValueError("The price CSV has no timestamp_utc column.")

updated = set()

for row in rows:
    timestamp = datetime.fromisoformat(
        row["timestamp_utc"].replace("Z", "+00:00")
    ).astimezone(utc)

    if timestamp in price_by_hour:
        row["day_ahead_price_eur_mwh"] = str(price_by_hour[timestamp])
        updated.add(timestamp)

if updated != set(price_by_hour):
    raise RuntimeError(
        "The CSV did not contain all 24 target hours. It was not changed."
    )

temporary_file = price_file.with_suffix(".tmp")
with temporary_file.open("w", encoding="utf-8", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)

temporary_file.replace(price_file)

raw_file = raw_folder / "entsoe_day_ahead_prices_20261121_retry.xml"
raw_file.write_bytes(xml_data)

print(f"Prices repaired for {delivery_date}: {len(updated)} hourly values.")
print(f"Updated CSV: {price_file}")
print(f"Raw response saved: {raw_file}")