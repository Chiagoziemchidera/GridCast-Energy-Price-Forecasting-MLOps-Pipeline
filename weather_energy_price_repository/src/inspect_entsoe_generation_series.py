from pathlib import Path
import xml.etree.ElementTree as ET


project_folder = Path(__file__).resolve().parent.parent
xml_file = (
    project_folder
    / "data"
    / "raw"
    / "entsoe_actual_generation_by_type_2025-01-01_to_2025-01-07.xml"
)


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    if element is None:
        return None

    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text.strip()
    return None


root = ET.parse(xml_file).getroot()
series_list = [
    element for element in root.iter()
    if local_name(element.tag) == "TimeSeries"
]

for number, series in enumerate(series_list, start=1):
    production_type = find_text(series, "psrType")
    sequence = find_text(
        series, "classificationSequence_AttributeInstanceComponent.position"
    )

    print(f"\nSeries {number}")
    print(f"  mRID: {find_text(series, 'mRID')}")
    print(f"  Production type: {production_type}")
    print(f"  Business type: {find_text(series, 'businessType')}")
    print(f"  Curve type: {find_text(series, 'curveType')}")
    print(f"  Sequence: {sequence}")
    print(f"  In bidding zone: {find_text(series, 'inBiddingZone_Domain')}")
    print(f"  Out bidding zone: {find_text(series, 'outBiddingZone_Domain')}")
    print(f"  In domain: {find_text(series, 'in_Domain')}")
    print(f"  Out domain: {find_text(series, 'out_Domain')}")

    periods = [
        element for element in series.iter()
        if local_name(element.tag) == "Period"
    ]

    for period_number, period in enumerate(periods, start=1):
        points = [
            point for point in period.iter()
            if local_name(point.tag) == "Point"
        ]
        samples = [
            (
                find_text(point, "position"),
                find_text(point, "quantity"),
            )
            for point in points[:3]
        ]

        print(
            f"  Period {period_number}: "
            f"start={find_text(period, 'start')}, "
            f"end={find_text(period, 'end')}, "
            f"resolution={find_text(period, 'resolution')}, "
            f"points={len(points)}, "
            f"first_points={samples}"
        )