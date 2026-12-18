import xml.etree.ElementTree as ET
from pathlib import Path


project_folder = Path(__file__).resolve().parent.parent
raw_folder = project_folder / "data" / "raw"

files = [
    raw_folder / "entsoe_actual_load_2025-01-01_to_2025-01-07.xml",
    raw_folder / "entsoe_day_ahead_prices_2025-01-01_to_2025-01-07.xml",
]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text
    return None


for file_path in files:
    print(f"\nFile: {file_path.name}")
    root = ET.parse(file_path).getroot()

    series_list = [
        element for element in root.iter()
        if local_name(element.tag) == "TimeSeries"
    ]
    print(f"Time series returned: {len(series_list)}")

    for series_number, series in enumerate(series_list, start=1):
        print(
            f"Series {series_number} metadata: "
            f"businessType={find_text(series, 'businessType')}, "
            f"curveType={find_text(series, 'curveType')}, "
            f"currency={find_text(series, 'currency_Unit.name')}, "
            f"priceUnit={find_text(series, 'price_Measure_Unit.name')}"
        )

        periods = [
            element for element in series.iter()
            if local_name(element.tag) == "Period"
        ]

        for period_number, period in enumerate(periods, start=1):
            points = [
                element for element in period.iter()
                if local_name(element.tag) == "Point"
            ]
            print(
                f"  Period {period_number}: "
                f"start={find_text(period, 'start')}, "
                f"end={find_text(period, 'end')}, "
                f"resolution={find_text(period, 'resolution')}, "
                f"points={len(points)}"
            )