import argparse
from collections import Counter
from pathlib import Path
import xml.etree.ElementTree as ET


PROJECT = Path(__file__).resolve().parent.parent
RAW_FOLDER = PROJECT / "data" / "raw"


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def direct_text(element, name):
    """Read a direct child without accidentally reading another series."""
    for child in element:
        if local_name(child.tag) == name:
            return (child.text or "").strip() or None
    return None


def inspect_file(path):
    root = ET.parse(path).getroot()

    print("\nFILE:", path.name)
    print("Document type:", local_name(root.tag))
    print("Document created:", direct_text(root, "createdDateTime"))
    print("Document revision:", direct_text(root, "revisionNumber"))

    series_list = [
        element
        for element in root.iter()
        if local_name(element.tag) == "TimeSeries"
    ]

    print("Total time series:", len(series_list))

    type_counts = Counter()

    for number, series in enumerate(series_list, start=1):
        psr = direct_text(series, "psrType")

        # Some XML schemas put production type inside a nested element.
        if psr is None:
            for element in series.iter():
                if local_name(element.tag) == "psrType":
                    psr = (element.text or "").strip() or None
                    break

        type_counts[psr or "UNKNOWN"] += 1

        print(f"\n{'-' * 60}")
        print(f"Series {number}")
        print("Production type:", psr)
        print("mRID:", direct_text(series, "mRID"))
        print("Business type:", direct_text(series, "businessType"))
        print("Curve type:", direct_text(series, "curveType"))

        # Display all domain fields exactly as present in the XML.
        domains = []

        for child in series:
            tag = local_name(child.tag)

            if "domain" in tag.lower() or "biddingzone" in tag.lower():
                value = "".join(child.itertext()).strip()
                domains.append((tag, value))

        if domains:
            for tag, value in domains:
                print(f"{tag}: {value}")
        else:
            print("Domain fields: NONE")

        periods = [
            child
            for child in series
            if local_name(child.tag) == "Period"
        ]

        for period_number, period in enumerate(periods, start=1):
            interval = next(
                (
                    child
                    for child in period
                    if local_name(child.tag) == "timeInterval"
                ),
                None,
            )

            start = (
                direct_text(interval, "start")
                if interval is not None
                else None
            )

            end = (
                direct_text(interval, "end")
                if interval is not None
                else None
            )

            resolution = direct_text(period, "resolution")

            points = [
                child
                for child in period
                if local_name(child.tag) == "Point"
            ]

            print(
                f"Period {period_number}: "
                f"start={start}, end={end}, "
                f"resolution={resolution}, points={len(points)}"
            )

            for point in points[:3]:
                print(
                    "  position=",
                    direct_text(point, "position"),
                    " quantity=",
                    direct_text(point, "quantity"),
                )

    print("\nPRODUCTION TYPE SUMMARY")

    for psr, count in sorted(type_counts.items()):
        print(f"{psr}: {count} series")

    print("\nInspection completed. No data was changed.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--date",
        default="2026-12-14",
        help="Delivery date in YYYY-MM-DD format",
    )
    args = parser.parse_args()

    files = sorted(
        RAW_FOLDER.glob(
            f"entsoe_actual_generation_by_type_{args.date}_*.xml"
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    if not files:
        raise FileNotFoundError(
            f"No saved generation XML found for {args.date} "
            f"in {RAW_FOLDER}"
        )

    print("Matching files:", len(files))
    print("Inspecting most recently saved file:", files[0])

    inspect_file(files[0])


if __name__ == "__main__":
    main()