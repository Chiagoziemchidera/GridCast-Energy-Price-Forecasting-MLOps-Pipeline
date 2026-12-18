import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path


project = Path(__file__).resolve().parent.parent
xml_file = project / "data" / "raw" / "entsoe_day_ahead_prices_202611.xml"

start = datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc)
end = datetime(2026, 11, 21, 23, 0, tzinfo=timezone.utc)


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted):
    for child in element.iter():
        if local_name(child.tag) == wanted and child.text:
            return child.text.strip()
    return None


if not xml_file.exists():
    raise FileNotFoundError(f"Monthly price XML not found: {xml_file}")

root = ET.parse(xml_file).getroot()
series_count = 0
matches = 0

print(f"XML document: {local_name(root.tag)}")

for series in root.iter():
    if local_name(series.tag) != "TimeSeries":
        continue

    series_count += 1
    sequence = find_text(
        series,
        "classificationSequence_AttributeInstanceComponent.position",
    )
    business_type = find_text(series, "businessType")

    for period in series.iter():
        if local_name(period.tag) != "Period":
            continue

        start_text = find_text(period, "start")
        end_text = find_text(period, "end")
        resolution = find_text(period, "resolution")

        if not start_text or not end_text:
            continue

        period_start = datetime.fromisoformat(
            start_text.replace("Z", "+00:00")
        ).astimezone(timezone.utc)
        period_end = datetime.fromisoformat(
            end_text.replace("Z", "+00:00")
        ).astimezone(timezone.utc)

        if period_start < end and period_end > start:
            matches += 1
            point_count = sum(
                1 for item in period.iter()
                if local_name(item.tag) == "Point"
            )
            print(
                f"Series {series_count}: sequence={sequence}, "
                f"businessType={business_type}, resolution={resolution}, "
                f"start={period_start.isoformat()}, "
                f"end={period_end.isoformat()}, points={point_count}"
            )

print(f"Time series in file: {series_count}")
print(f"Periods overlapping November 21 Germany time: {matches}")

if matches == 0:
    print("The monthly XML contains no price period for that day.")