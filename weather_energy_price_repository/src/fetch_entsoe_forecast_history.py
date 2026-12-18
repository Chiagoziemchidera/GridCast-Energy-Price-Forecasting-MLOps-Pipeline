import os
import time
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, datetime, time as datetime_time, timezone
from getpass import getpass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


project = Path(__file__).resolve().parent.parent
raw_folder = project / "data" / "raw"
raw_folder.mkdir(parents=True, exist_ok=True)

token = os.getenv("ENTSOE_API_TOKEN")
if not token:
    token = getpass("ENTSO-E token: ")
if not token:
    raise SystemExit("No ENTSO-E token supplied.")

api_url = "https://web-api.tp.entsoe.eu/api"
germany = "10Y1001A1001A82H"
berlin = ZoneInfo("Europe/Berlin")

start_month = date(2020, 1, 1)
end_month_exclusive = date(2027, 1, 1)

datasets = [
    {
        "name": "load_forecast",
        "document_type": "A65",
        "domain_parameter": "outBiddingZone_Domain",
    },
    {
        "name": "wind_solar_forecast",
        "document_type": "A69",
        "domain_parameter": "in_Domain",
    },
    {
        "name": "generation_forecast",
        "document_type": "A71",
        "domain_parameter": "in_Domain",
    },
]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def next_month(month):
    if month.month == 12:
        return date(month.year + 1, 1, 1)
    return date(month.year, month.month + 1, 1)


def summarize(xml_data):
    root = ET.fromstring(xml_data)
    series_count = 0
    points_by_resolution = Counter()

    for element in root.iter():
        if local_name(element.tag) == "TimeSeries":
            series_count += 1

        if local_name(element.tag) == "Period":
            resolution = "unknown"
            points = 0

            for child in element.iter():
                name = local_name(child.tag)
                if name == "resolution" and child.text:
                    resolution = child.text.strip()
                elif name == "Point":
                    points += 1

            points_by_resolution[resolution] += points

    return series_count, dict(points_by_resolution)


def fetch_xml(parameters):
    url = api_url + "?" + urlencode(parameters)
    request = Request(
        url,
        headers={"User-Agent": "weather-energy-forecasting"},
    )
    retry_delays = [5, 15, 30]

    for attempt in range(4):
        try:
            with urlopen(request, timeout=180) as response:
                return response.read()

        except HTTPError as error:
            retryable = {408, 429, 500, 502, 503, 504, 599}
            if error.code not in retryable or attempt == 3:
                raise RuntimeError(
                    f"ENTSO-E HTTP {error.code}. "
                    "The request URL and token were not printed."
                ) from None

            delay = retry_delays[attempt]
            print(f"Temporary HTTP {error.code}; retrying in {delay} seconds.")
            time.sleep(delay)

        except (URLError, TimeoutError, ConnectionError) as error:
            if attempt == 3:
                raise RuntimeError(
                    f"ENTSO-E connection failed after four attempts: {error}"
                ) from None

            delay = retry_delays[attempt]
            print(f"Connection issue; retrying in {delay} seconds.")
            time.sleep(delay)

    raise RuntimeError("ENTSO-E request failed.")


totals = {
    dataset["name"]: {"months_with_data": 0, "series": 0, "points": Counter()}
    for dataset in datasets
}

month = start_month

while month < end_month_exclusive:
    following_month = next_month(month)
    month_text = month.strftime("%Y%m")

    local_start = datetime.combine(
        month, datetime_time.min, tzinfo=berlin
    )
    local_end = datetime.combine(
        following_month, datetime_time.min, tzinfo=berlin
    )

    period_start = local_start.astimezone(timezone.utc).strftime("%Y%m%d%H%M")
    period_end = local_end.astimezone(timezone.utc).strftime("%Y%m%d%H%M")

    print(f"\nDelivery month: {month_text}")

    for dataset in datasets:
        name = dataset["name"]
        file_path = raw_folder / (
            f"entsoe_historical_{name}_{month_text}.xml"
        )

        xml_data = None

        # Reuse only a saved XML file that contains time series.
        if file_path.exists():
            try:
                cached = file_path.read_bytes()
                cached_series, _ = summarize(cached)
                if cached_series:
                    xml_data = cached
                    print(f"  {name}: using saved file")
            except ET.ParseError:
                xml_data = None

        if xml_data is None:
            parameters = {
                "securityToken": token,
                "documentType": dataset["document_type"],
                "processType": "A01",
                dataset["domain_parameter"]: germany,
                "periodStart": period_start,
                "periodEnd": period_end,
            }

            xml_data = fetch_xml(parameters)
            file_path.write_bytes(xml_data)
            time.sleep(0.5)

        series_count, point_counts = summarize(xml_data)

        if series_count:
            totals[name]["months_with_data"] += 1
            totals[name]["series"] += series_count

        for resolution, count in point_counts.items():
            totals[name]["points"][resolution] += count

        print(
            f"  {name}: time series={series_count}; "
            f"points by resolution={point_counts or 'none'}"
        )
        if series_count:
            print(f"  Saved: {file_path.name}")

    month = following_month


print("\nHistorical forecast fetch finished.")
for dataset in datasets:
    name = dataset["name"]
    result = totals[name]
    print(f"\n{name}:")
    print(f"  Months with forecast data: {result['months_with_data']}")
    print(f"  Time series returned: {result['series']}")
    print(f"  Points by resolution: {dict(result['points'])}")