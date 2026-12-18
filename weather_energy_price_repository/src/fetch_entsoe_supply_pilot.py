import os
from datetime import datetime, time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET


# One-week pilot, aligned to the existing January 2025 data.
berlin = ZoneInfo("Europe/Berlin")
start = datetime.combine(datetime(2025, 1, 1).date(), time.min, tzinfo=berlin)
end = datetime.combine(datetime(2025, 1, 8).date(), time.min, tzinfo=berlin)

token = os.getenv("ENTSOE_API_TOKEN")
if not token:
    raise RuntimeError(
        "ENTSOE_API_TOKEN is not set in this PowerShell session."
    )

project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"
raw_folder.mkdir(parents=True, exist_ok=True)

parameters = {
    "securityToken": token,
    "documentType": "A75",       # Actual generation per production type
    "processType": "A16",        # Realised data
    "in_Domain": "10Y1001A1001A83F",
    "periodStart": start.astimezone(ZoneInfo("UTC")).strftime("%Y%m%d%H%M"),
    "periodEnd": end.astimezone(ZoneInfo("UTC")).strftime("%Y%m%d%H%M"),
}

url = "https://web-api.tp.entsoe.eu/api?" + urlencode(parameters)
output_file = raw_folder / "entsoe_actual_generation_by_type_2025-01-01_to_2025-01-07.xml"

try:
    with urlopen(url, timeout=120) as response:
        xml_data = response.read()
except HTTPError as error:
    body = error.read().decode("utf-8", errors="replace")
    raise RuntimeError(
        f"ENTSO-E returned HTTP {error.code}. Response: {body[:1200]}"
    ) from None
except URLError as error:
    raise RuntimeError(f"Could not reach ENTSO-E: {error.reason}") from None

output_file.write_bytes(xml_data)
root = ET.fromstring(xml_data)


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


series = [
    element for element in root.iter()
    if local_name(element.tag) == "TimeSeries"
]

print(f"Raw response saved to: {output_file}")
print(f"Time series returned: {len(series)}")

for number, time_series in enumerate(series, start=1):
    production_type = find_text(time_series, "psrType")

    periods = [
        element for element in time_series.iter()
        if local_name(element.tag) == "Period"
    ]

    for period_number, period in enumerate(periods, start=1):
        resolution = find_text(period, "resolution")
        points = sum(
            1 for element in period.iter()
            if local_name(element.tag) == "Point"
        )
        print(
            f"Series {number}, period {period_number}: "
            f"production_type={production_type}, "
            f"resolution={resolution}, points={points}"
        )

if not series:
    print("No generation time series were returned. Check the saved XML response.")