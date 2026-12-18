import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date, datetime, time as datetime_time, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
import socket
from http.client import IncompleteRead


token = __import__("os").getenv("ENTSOE_API_TOKEN")
if not token:
    raise SystemExit(
        "ENTSOE_API_TOKEN is not set. Use the same PowerShell "
        "terminal where you set the token."
    )

project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
raw_folder.mkdir(parents=True, exist_ok=True)

api_url = "https://web-api.tp.entsoe.eu/api"
germany_de_lu = "10Y1001A1001A82H"
germany_timezone = ZoneInfo("Europe/Berlin")

start_month = date(2020, 1, 1)
end_month_exclusive = date(2027, 1, 1)


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


def summarize_xml(xml_data):
    root = ET.fromstring(xml_data)
    series_count = sum(
        1 for element in root.iter()
        if local_name(element.tag) == "TimeSeries"
    )
    points_by_resolution = defaultdict(int)

    for period in root.iter():
        if local_name(period.tag) != "Period":
            continue

        resolution = find_text(period, "resolution") or "unknown"
        point_count = sum(
            1 for element in period.iter()
            if local_name(element.tag) == "Point"
        )
        points_by_resolution[resolution] += point_count

    return series_count, dict(points_by_resolution)


def next_month(first_day):
    if first_day.month == 12:
        return date(first_day.year + 1, 1, 1)
    return date(first_day.year, first_day.month + 1, 1)


def fetch_or_read(dataset_name, month_text, parameters):
    file_path = raw_folder / f"entsoe_{dataset_name}_{month_text}.xml"

    if file_path.exists() and month_text < "202611":
        xml_data = file_path.read_bytes()
    else:
        url = api_url + "?" + urlencode(parameters)
        request = Request(
            url,
            headers={"User-Agent": "weather-energy-forecasting"},
        )

        retry_delays = [5, 15, 30]
        xml_data = None

        for attempt in range(1, 5):
            try:
                with urlopen(request, timeout=180) as response:
                    xml_data = response.read()

                # Confirm the response is valid XML before saving it.
                ET.fromstring(xml_data)

            except HTTPError as error:
                retryable_codes = {408, 429, 500, 502, 503, 504, 599}

                if error.code not in retryable_codes or attempt == 4:
                    raise SystemExit(
                        f"ENTSO-E returned HTTP {error.code} for "
                        f"{dataset_name}, {month_text}. "
                        "The request URL and token were not printed."
                    ) from None

                delay = retry_delays[attempt - 1]
                print(
                    f"Temporary HTTP {error.code} response for "
                    f"{dataset_name}, {month_text}. "
                    f"Retrying in {delay} seconds..."
                )
                time.sleep(delay)

            except (
                ConnectionError,
                TimeoutError,
                socket.timeout,
                URLError,
                IncompleteRead,
                ET.ParseError,
            ):
                if attempt == 4:
                    raise SystemExit(
                        f"The connection or response failed four times for "
                        f"{dataset_name}, {month_text}. "
                        "Completed monthly files remain saved. "
                        "Rerun the script when the connection is stable."
                    ) from None

                delay = retry_delays[attempt - 1]
                print(
                    f"Temporary connection or response problem for "
                    f"{dataset_name}, {month_text}. "
                    f"Retrying in {delay} seconds..."
                )
                time.sleep(delay)

            else:
                file_path.write_bytes(xml_data)
                time.sleep(1)
                break

    series_count, point_counts = summarize_xml(xml_data)
    return file_path, series_count, point_counts

overall_points = {
    "actual_load": defaultdict(int),
    "day_ahead_prices": defaultdict(int),
}
months_without_points = {
    "actual_load": [],
    "day_ahead_prices": [],
}

month = start_month

while month < end_month_exclusive:
    following_month = next_month(month)
    month_text = month.strftime("%Y%m")

    # ENTSO-E expects UTC boundaries. Convert German local month
    # boundaries so each request covers the intended full month.
    local_start = datetime.combine(
        month, datetime_time.min, tzinfo=germany_timezone
    )
    local_end = datetime.combine(
        following_month, datetime_time.min, tzinfo=germany_timezone
    )
    period_start = local_start.astimezone(timezone.utc).strftime(
        "%Y%m%d%H%M"
    )
    period_end = local_end.astimezone(timezone.utc).strftime(
        "%Y%m%d%H%M"
    )

    common_parameters = {
        "securityToken": token,
        "periodStart": period_start,
        "periodEnd": period_end,
    }

    load_parameters = {
        **common_parameters,
        "documentType": "A65",
        "processType": "A16",
        "outBiddingZone_Domain": germany_de_lu,
    }

    price_parameters = {
        **common_parameters,
        "documentType": "A44",
        "in_Domain": germany_de_lu,
        "out_Domain": germany_de_lu,
    }

    print(f"Checking ENTSO-E data for {month_text}...")

    for dataset_name, parameters in [
        ("actual_load", load_parameters),
        ("day_ahead_prices", price_parameters),
    ]:
        file_path, series_count, point_counts = fetch_or_read(
            dataset_name, month_text, parameters
        )

        total_points = sum(point_counts.values())
        if total_points == 0:
            months_without_points[dataset_name].append(month_text)

        for resolution, count in point_counts.items():
            overall_points[dataset_name][resolution] += count

        resolution_summary = ", ".join(
            f"{resolution}: {count} points"
            for resolution, count in sorted(point_counts.items())
        ) or "no time-series points"

        print(
            f"  {dataset_name}: {series_count} time series; "
            f"{resolution_summary}"
        )
        print(f"  Saved: {file_path.name}")

    month = following_month


print("\nENTSO-E coverage scan finished.")
for dataset_name in ("actual_load", "day_ahead_prices"):
    print(f"\n{dataset_name}:")
    print(f"  Total points by resolution: {dict(overall_points[dataset_name])}")
    empty_months = months_without_points[dataset_name]
    print(f"  Months with no points: {empty_months or 'none'}")