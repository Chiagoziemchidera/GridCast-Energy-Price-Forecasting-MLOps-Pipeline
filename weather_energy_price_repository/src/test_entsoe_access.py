import os
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


token = os.getenv("ENTSOE_API_TOKEN")
if not token:
    raise SystemExit(
        "ENTSOE_API_TOKEN is not set. Set it in this PowerShell session first."
    )

project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
raw_folder.mkdir(parents=True, exist_ok=True)

# Request the same full Berlin-local dates as the weather test.
berlin = ZoneInfo("Europe/Berlin")
local_start = datetime(2025, 1, 1, 0, 0, tzinfo=berlin)
local_end = datetime(2025, 1, 8, 0, 0, tzinfo=berlin)

# ENTSO-E request boundaries are provided in UTC.
period_start = local_start.astimezone(timezone.utc).strftime("%Y%m%d%H%M")
period_end = local_end.astimezone(timezone.utc).strftime("%Y%m%d%H%M")

germany_de_lu = "10Y1001A1001A82H"

requests = {
    "actual_load": {
        "securityToken": token,
        "documentType": "A65",
        "processType": "A16",
        "outBiddingZone_Domain": germany_de_lu,
        "periodStart": period_start,
        "periodEnd": period_end,
    },
    "day_ahead_prices": {
        "securityToken": token,
        "documentType": "A44",
        "in_Domain": germany_de_lu,
        "out_Domain": germany_de_lu,
        "periodStart": period_start,
        "periodEnd": period_end,
    },
}


def local_name(tag):
    """Remove the XML namespace from a tag name."""
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


for dataset_name, parameters in requests.items():
    query_string = urlencode(parameters)
    url = "https://web-api.tp.entsoe.eu/api?" + query_string
    request = Request(url, headers={"User-Agent": "weather-energy-forecasting"})

    try:
        with urlopen(request, timeout=60) as response:
            xml_data = response.read()
    except HTTPError as error:
        raise SystemExit(
            f"{dataset_name} request failed with HTTP {error.code}. "
            "Check that the token is set correctly and API access is active."
        ) from None
    except URLError as error:
        raise SystemExit(
            f"{dataset_name} request could not reach ENTSO-E: {error.reason}"
        ) from None

    file_path = raw_folder / (
        f"entsoe_{dataset_name}_2025-01-01_to_2025-01-07.xml"
    )
    file_path.write_bytes(xml_data)

    root = ET.fromstring(xml_data)
    points = [
        element for element in root.iter()
        if local_name(element.tag) == "Point"
    ]
    periods = [
        element for element in root.iter()
        if local_name(element.tag) == "Period"
    ]

    print(f"\n{dataset_name}")
    print(f"Raw response saved to: {file_path}")
    print(f"Time-series points returned: {len(points)}")

    if periods:
        print(f"First period starts: {find_text(periods[0], 'start')}")
        print(f"Data resolution: {find_text(periods[0], 'resolution')}")

    for point in points[:3]:
        position = find_text(point, "position")
        value = (
            find_text(point, "quantity")
            or find_text(point, "price.amount")
        )
        print(f"Sample point: position={position}, value={value}")

    if not points:
        message = find_text(root, "text")
        if message:
            print(f"ENTSO-E response message: {message}")