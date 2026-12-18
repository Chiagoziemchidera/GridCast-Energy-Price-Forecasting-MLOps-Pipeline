import xml.etree.ElementTree as ET
from pathlib import Path


project_folder = Path(__file__).resolve().parent.parent
file_path = (
    project_folder
    / "data"
    / "raw"
    / "entsoe_day_ahead_prices_2025-01-01_to_2025-01-07.xml"
)


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


root = ET.parse(file_path).getroot()

for series in root.iter():
    if local_name(series.tag) != "TimeSeries":
        continue

    series_id = find_text(series, "mRID")
    sequence = find_text(
        series,
        "classificationSequence_AttributeInstanceComponent.position",
    )

    for period in series.iter():
        if local_name(period.tag) != "Period":
            continue

        point_count = sum(
            1 for item in period.iter()
            if local_name(item.tag) == "Point"
        )

        print(
            f"mRID={series_id}, sequence={sequence}, "
            f"start={find_text(period, 'start')}, "
            f"resolution={find_text(period, 'resolution')}, "
            f"points={point_count}"
        )