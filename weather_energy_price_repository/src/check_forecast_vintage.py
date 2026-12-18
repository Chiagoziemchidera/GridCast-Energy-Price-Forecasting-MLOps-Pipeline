import os
import xml.etree.ElementTree as ET
from datetime import date, datetime, time as datetime_time, timezone
from getpass import getpass
from pathlib import Path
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

delivery_date = date(2026, 11, 21)
berlin = ZoneInfo("Europe/Berlin")
germany = "10Y1001A1001A82H"

local_start = datetime.combine(
    delivery_date, datetime_time.min, tzinfo=berlin
)
local_end = datetime.combine(
    date(2026, 11, 22), datetime_time.min, tzinfo=berlin
)

period_start = local_start.astimezone(timezone.utc).strftime("%Y%m%d%H%M")
period_end = local_end.astimezone(timezone.utc).strftime("%Y%m%d%H%M")

datasets = [
    ("load_forecast", "A65", "outBiddingZone_Domain"),
    ("wind_solar_forecast", "A69", "in_Domain"),
    ("generation_forecast", "A71", "in_Domain"),
]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted):
    for child in element.iter():
        if local_name(child.tag) == wanted and child.text:
            return child.text.strip()
    return None


for name, document_type, domain_parameter in datasets:
    parameters = {
        "securityToken": token,
        "documentType": document_type,
        "processType": "A01",
        domain_parameter: germany,
        "periodStart": period_start,
        "periodEnd": period_end,
    }

    request = Request(
        "https://web-api.tp.entsoe.eu/api?" + urlencode(parameters),
        headers={"User-Agent": "weather-energy-forecasting"},
    )

    with urlopen(request, timeout=120) as response:
        xml_data = response.read()

    root = ET.fromstring(xml_data)
    output = raw_folder / f"entsoe_vintage_check_{name}_20261121.xml"
    output.write_bytes(xml_data)

    series_list = [
        item for item in root.iter()
        if local_name(item.tag) == "TimeSeries"
    ]

    print(f"\n{name}")
    print(f"  Response document created: {find_text(root, 'createdDateTime')}")
    print(f"  Response document ID: {find_text(root, 'mRID')}")
    print(f"  Revision: {find_text(root, 'revisionNumber')}")
    print(f"  Time series returned: {len(series_list)}")
    print(f"  Raw response saved: {output.name}")

    for index, series in enumerate(series_list, start=1):
        point_count = sum(
            1 for item in series.iter()
            if local_name(item.tag) == "Point"
        )
        print(
            f"  Series {index}: "
            f"businessType={find_text(series, 'businessType')}, "
            f"psrType={find_text(series, 'psrType')}, "
            f"sequence={find_text(series, 'classificationSequence_AttributeInstanceComponent.position')}, "
            f"points={point_count}"
        )

        for period in series.iter():
            if local_name(period.tag) == "Period":
                print(
                    f"    Period: start={find_text(period, 'start')}, "
                    f"end={find_text(period, 'end')}, "
                    f"resolution={find_text(period, 'resolution')}"
                )