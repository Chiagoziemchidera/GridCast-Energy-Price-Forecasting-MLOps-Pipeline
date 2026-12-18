import os
import time
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET


delivery_date = date(2025, 1, 1)
berlin = ZoneInfo("Europe/Berlin")
utc = timezone.utc

delivery_start_local = datetime.combine(
    delivery_date,
    datetime_time.min,
    tzinfo=berlin,
)
delivery_end_local = delivery_start_local + timedelta(days=1)

period_start = delivery_start_local.astimezone(utc)
period_end = delivery_end_local.astimezone(utc)

# Germany-Luxembourg bidding zone used by the price dataset.
delu_bidding_zone = "10Y1001A1001A82H"

token = os.getenv("ENTSOE_API_TOKEN")
if not token:
    raise RuntimeError(
        "ENTSOE_API_TOKEN is not set in this PowerShell session."
    )

project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
raw_folder.mkdir(parents=True, exist_ok=True)

datasets = [
    (
        "day_ahead_load_forecast",
        {
            "documentType": "A65",
            "processType": "A01",
            "outBiddingZone_Domain": delu_bidding_zone,
        },
    ),
    (
        "day_ahead_wind_solar_forecast",
        {
            "documentType": "A69",
            "processType": "A01",
            "in_Domain": delu_bidding_zone,
        },
    ),
    (
        "day_ahead_aggregated_generation_forecast",
        {
            "documentType": "A71",
            "processType": "A01",
            "in_Domain": delu_bidding_zone,
        },
    ),
]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    if element is None:
        return None

    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text.strip()

    return None


def inspect_response(dataset_name, xml_data, output_file):
    root = ET.fromstring(xml_data)
    time_series = [
        element for element in root.iter()
        if local_name(element.tag) == "TimeSeries"
    ]

    output_file.write_bytes(xml_data)

    print(f"\n{dataset_name}")
    print(f"Raw response saved to: {output_file}")
    print(f"Response document: {local_name(root.tag)}")
    print(f"Document created: {find_text(root, 'createdDateTime')}")
    print(f"Time series returned: {len(time_series)}")

    if not time_series:
        print(xml_data.decode("utf-8", errors="replace")[:1000])
        return

    for series_number, series in enumerate(time_series, start=1):
        print(f"  Series {series_number}")
        print(f"    mRID: {find_text(series, 'mRID')}")
        print(f"    businessType: {find_text(series, 'businessType')}")
        print(f"    psrType: {find_text(series, 'psrType')}")
        print(f"    curveType: {find_text(series, 'curveType')}")

        in_domain = (
            find_text(series, "inBiddingZone_Domain.mRID")
            or find_text(series, "in_Domain.mRID")
        )
        out_domain = (
            find_text(series, "outBiddingZone_Domain.mRID")
            or find_text(series, "out_Domain.mRID")
        )

        print(f"    in domain: {in_domain}")
        print(f"    out domain: {out_domain}")

        periods = [
            element for element in series.iter()
            if local_name(element.tag) == "Period"
        ]

        for period_number, period in enumerate(periods, start=1):
            points = [
                element for element in period.iter()
                if local_name(element.tag) == "Point"
            ]
            samples = [
                (
                    find_text(point, "position"),
                    find_text(point, "quantity"),
                )
                for point in points[:3]
            ]

            print(
                f"    Period {period_number}: "
                f"start={find_text(period, 'start')}, "
                f"end={find_text(period, 'end')}, "
                f"resolution={find_text(period, 'resolution')}, "
                f"points={len(points)}, "
                f"first_points={samples}"
            )


for dataset_name, dataset_parameters in datasets:
    parameters = {
        **dataset_parameters,
        "securityToken": token,
        "periodStart": period_start.strftime("%Y%m%d%H%M"),
        "periodEnd": period_end.strftime("%Y%m%d%H%M"),
    }

    url = (
        "https://web-api.tp.entsoe.eu/api?"
        + urlencode(parameters)
    )

    output_file = (
        raw_folder
        / f"entsoe_{dataset_name}_{delivery_date.isoformat()}.xml"
    )

    for attempt in range(5):
        try:
            with urlopen(url, timeout=120) as response:
                xml_data = response.read()

            inspect_response(dataset_name, xml_data, output_file)
            break

        except HTTPError as error:
            response_text = error.read().decode(
                "utf-8",
                errors="replace",
            )[:1000]

            if error.code in (429, 500, 502, 503, 504) and attempt < 4:
                wait_seconds = 2 ** (attempt + 1)
                print(
                    f"{dataset_name}: HTTP {error.code}; "
                    f"retrying in {wait_seconds} seconds..."
                )
                time.sleep(wait_seconds)
                continue

            raise RuntimeError(
                f"{dataset_name}: ENTSO-E HTTP {error.code}: "
                f"{response_text}"
            ) from None

        except (URLError, TimeoutError, ConnectionResetError) as error:
            if attempt == 4:
                raise RuntimeError(
                    f"{dataset_name}: request failed after five attempts: "
                    f"{error}"
                ) from None

            wait_seconds = 2 ** (attempt + 1)
            print(
                f"{dataset_name}: connection problem; "
                f"retrying in {wait_seconds} seconds..."
            )
            time.sleep(wait_seconds)

    time.sleep(0.5)

print("\nForecast pilot requests finished.")