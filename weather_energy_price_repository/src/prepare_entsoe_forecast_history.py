import csv
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


project = Path(__file__).resolve().parent.parent
raw_folder = project / "data" / "raw"
processed_folder = project / "data" / "processed"
processed_folder.mkdir(parents=True, exist_ok=True)

berlin = ZoneInfo("Europe/Berlin")
utc = timezone.utc

start_utc = datetime(2020, 1, 1, tzinfo=berlin).astimezone(utc)
end_utc = datetime(2026, 12, 11, tzinfo=berlin).astimezone(utc)

datasets = [
    "load_forecast",
    "wind_solar_forecast",
    "generation_forecast",
]

months = [
    f"{year}{month:02d}"
    for year in range(2020, 2027)
    for month in range(1, 13)
]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def find_text(element, wanted_name):
    for child in element.iter():
        if local_name(child.tag) == wanted_name and child.text:
            return child.text.strip()
    return None


def parse_utc(value):
    return datetime.fromisoformat(
        value.replace("Z", "+00:00")
    ).astimezone(utc)


def interval_length(resolution):
    values = {
        "PT15M": timedelta(minutes=15),
        "PT30M": timedelta(minutes=30),
        "PT60M": timedelta(hours=1),
    }
    return values.get(resolution)


rows = []
rows_by_dataset = Counter()
missing_created_time = Counter()
created_times_by_dataset = defaultdict(list)
psr_types_by_dataset = defaultdict(Counter)
missing_files = []

for dataset in datasets:
    for month in months:
        xml_file = raw_folder / (
            f"entsoe_historical_{dataset}_{month}.xml"
        )

        if not xml_file.exists():
            missing_files.append(xml_file.name)
            continue

        try:
            root = ET.parse(xml_file).getroot()
        except ET.ParseError as error:
            raise RuntimeError(
                f"Invalid XML file {xml_file.name}: {error}"
            ) from error

        created_text = find_text(root, "createdDateTime")
        created_at = parse_utc(created_text) if created_text else None

        revision_number = find_text(root, "revisionNumber")
        document_mrid = find_text(root, "mRID")

        for series in root.iter():
            if local_name(series.tag) != "TimeSeries":
                continue

            series_mrid = find_text(series, "mRID")
            business_type = find_text(series, "businessType")
            psr_type = find_text(series, "psrType")
            curve_type = find_text(series, "curveType") or ""
            sequence = find_text(
                series,
                "classificationSequence_AttributeInstanceComponent.position",
            )
            quantity_unit = find_text(
                series,
                "quantity_Measure_Unit.name",
            )

            psr_types_by_dataset[dataset][psr_type or "none"] += 1

            for period in series.iter():
                if local_name(period.tag) != "Period":
                    continue

                start_text = find_text(period, "start")
                end_text = find_text(period, "end")
                resolution = find_text(period, "resolution")
                step = interval_length(resolution or "")

                if not start_text or not end_text or not step:
                    continue

                period_start = parse_utc(start_text)
                period_end = parse_utc(end_text)

                if period_end <= start_utc or period_start >= end_utc:
                    continue

                interval_count = int(
                    (period_end - period_start).total_seconds()
                    / step.total_seconds()
                )

                points = []
                for point in period.iter():
                    if local_name(point.tag) != "Point":
                        continue

                    position_text = find_text(point, "position")
                    value_text = (
                        find_text(point, "quantity")
                        or find_text(point, "price.amount")
                    )

                    if position_text and value_text:
                        points.append(
                            (int(position_text), float(value_text))
                        )

                points.sort()

                expanded = []
                for index, (position, value) in enumerate(points):
                    if curve_type == "A03":
                        next_position = (
                            points[index + 1][0]
                            if index + 1 < len(points)
                            else interval_count + 1
                        )
                    else:
                        next_position = position + 1

                    for current_position in range(position, next_position):
                        timestamp = period_start + step * (current_position - 1)

                        if start_utc <= timestamp < end_utc:
                            expanded.append((timestamp, value))

                for timestamp, value in expanded:
                    rows.append({
                        "dataset_name": dataset,
                        "timestamp_utc": timestamp.isoformat(),
                        "document_created_at_utc": (
                            created_at.isoformat() if created_at else ""
                        ),
                        "revision_number": revision_number or "",
                        "document_mrid": document_mrid or "",
                        "series_mrid": series_mrid or "",
                        "sequence": sequence or "",
                        "business_type": business_type or "",
                        "psr_type": psr_type or "",
                        "resolution": resolution or "",
                        "curve_type": curve_type,
                        "quantity_unit": quantity_unit or "",
                        "value_mw": value,
                        "source_file": xml_file.name,
                    })

                    rows_by_dataset[dataset] += 1
                    if created_at:
                        created_times_by_dataset[dataset].append(created_at)
                    else:
                        missing_created_time[dataset] += 1


output_file = (
    processed_folder
    / "entsoe_day_ahead_forecasts_long_2020-01-01_to_2026-12-10.csv"
)

fieldnames = [
    "dataset_name",
    "timestamp_utc",
    "document_created_at_utc",
    "revision_number",
    "document_mrid",
    "series_mrid",
    "sequence",
    "business_type",
    "psr_type",
    "resolution",
    "curve_type",
    "quantity_unit",
    "value_mw",
    "source_file",
]

with output_file.open("w", encoding="utf-8", newline="") as file:
    writer = csv.DictWriter(file, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)

print(f"Parsed forecast records: {len(rows):,}")
for dataset in datasets:
    created = created_times_by_dataset[dataset]
    print(f"\n{dataset}:")
    print(f"  Records: {rows_by_dataset[dataset]:,}")
    print(f"  Production types: {dict(psr_types_by_dataset[dataset])}")
    print(f"  Records without document creation time: {missing_created_time[dataset]}")
    if created:
        print(f"  Earliest document creation time: {min(created).isoformat()}")
        print(f"  Latest document creation time:   {max(created).isoformat()}")

print(f"\nMonths/files not found: {missing_files or 'none'}")
print(f"Parsed forecast CSV saved to: {output_file}")